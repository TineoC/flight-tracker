"""Record every flight to or from Santo Domingo (SDQ) on the data branch, once a minute.

Writes to ./data (a checkout of the data branch):
  index.json                 flights in the air now or in the last two days, with the latest position
  flights/<date>/<cs>.json   one flight, with its full trail; the date is the local departure date
  routes.json                known SDQ flight numbers and airports, for the page's selector
  learned.json               routes looked up for flights missing from the main list
"""
import csv, io, json, math, os, re, shutil, subprocess, sys, time, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

DATA = os.environ.get("DATA_DIR", "data")
RUN_FOR = 5.4 * 3600     # stay inside one job's limit; the next queued run carries on
KEEP_DAYS = 30
HOUR = 3600_000          # every stored time is in milliseconds
STANDING = "https://vrs-standing-data.adsb.lol/"
FI, LOL = "https://opendata.adsb.fi/api/", "https://api.adsb.lol/v2/"
AIRLINE_CS = re.compile(r"(?!FAD)[A-Z]{3}\d{1,4}[A-Z]{0,2}")
SDQ = {"code": "SDQ", "name": "Santo Domingo", "lat": 18.4297, "lon": -69.6689, "tz": "America/Santo_Domingo"}
# Time zones by ICAO code, longest prefix first. Anything else is treated as US Eastern or UTC.
ZONES = {
    "KLAS": "America/Los_Angeles", "KLAX": "America/Los_Angeles", "KMEM": "America/Chicago",
    "KORD": "America/Chicago", "KMDW": "America/Chicago", "KBNA": "America/Chicago", "KIAH": "America/Chicago",
    "KHOU": "America/Chicago", "KDFW": "America/Chicago", "KMSY": "America/Chicago", "KMSP": "America/Chicago",
    "KDEN": "America/Denver", "K": "America/New_York", "CY": "America/Toronto", "MMUN": "America/Cancun",
    "MM": "America/Mexico_City", "MD": "America/Santo_Domingo", "TJ": "America/Puerto_Rico",
    "T": "America/Puerto_Rico", "MB": "America/Grand_Turk", "MG": "America/Guatemala", "MH": "America/Tegucigalpa",
    "MK": "America/Jamaica", "MN": "America/Managua", "MP": "America/Panama", "MR": "America/Costa_Rica",
    "MS": "America/El_Salvador", "MT": "America/Port-au-Prince", "MU": "America/Havana", "MY": "America/Nassau",
    "MZ": "America/Belize", "SA": "America/Argentina/Buenos_Aires", "SB": "America/Sao_Paulo",
    "SC": "America/Santiago", "SE": "America/Guayaquil", "SK": "America/Bogota", "SM": "America/Paramaribo",
    "SO": "America/Cayenne", "SP": "America/Lima", "SV": "America/Caracas", "SY": "America/Guyana",
    "EB": "Europe/Brussels", "ED": "Europe/Berlin", "EG": "Europe/London", "EH": "Europe/Amsterdam",
    "LE": "Europe/Madrid", "LF": "Europe/Paris", "LI": "Europe/Rome", "LP": "Europe/Lisbon",
    "LS": "Europe/Zurich", "LT": "Europe/Istanbul", "UU": "Europe/Moscow", "OM": "Asia/Dubai",
}


def zone(icao):
    return next((ZONES[icao[:n]] for n in (4, 2, 1) if icao[:n] in ZONES), "UTC")


def miles(a, b):
    p, q = math.radians(a["lat"]), math.radians(b["lat"])
    x = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(b["lon"] - a["lon"]) / 2) ** 2
    return 7917.5 * math.asin(min(1, math.sqrt(x)))


def get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "sdq-flight-tracker"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8-sig")


def read(path, default):
    try:
        with open(os.path.join(DATA, path)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write(path, doc):
    path = os.path.join(DATA, path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(doc, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- routes

def parse_routes(routes_csv, airports_csv):
    """Every callsign whose route touches SDQ, as {callsign: [airport codes]}, plus those airports."""
    routes = {}
    for r in csv.DictReader(io.StringIO(routes_csv)):
        stops = r["AirportCodes"].split("-")
        if "MDSD" in stops and len(stops) > 1 and AIRLINE_CS.fullmatch(r["Callsign"]):
            routes[r["Callsign"]] = stops
    need = {s for stops in routes.values() for s in stops}
    airports = {}
    for r in csv.DictReader(io.StringIO(airports_csv)):
        if r["ICAO"] in need:
            airports[r["ICAO"]] = {"code": r["IATA"] or r["ICAO"], "name": r["Location"].split(",")[0],
                                   "lat": float(r["Latitude"]), "lon": float(r["Longitude"]), "tz": zone(r["ICAO"])}
    airports["MDSD"] = SDQ
    return {cs: s for cs, s in routes.items() if all(x in airports for x in s)}, airports


def lookup(cs):
    """Route from adsbdb for a callsign the main list lacks: [origin, destination], or None if unknown."""
    try:
        r = json.loads(get(f"https://api.adsbdb.com/v0/callsign/{cs}", 10))["response"]["flightroute"]
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return [{"icao": a["icao_code"], "code": a["iata_code"] or a["icao_code"], "name": a["municipality"],
             "lat": a["latitude"], "lon": a["longitude"], "tz": zone(a["icao_code"])}
            for a in (r["origin"], r["destination"])]


class Routes:
    def __init__(self):
        saved = read("routes.json", {})
        self.routes, self.airports = saved.get("routes", {}), saved.get("airports", {})
        self.at, self.learned = saved.get("at", 0), read("learned.json", {})

    def refresh(self, now):
        if now - self.at < 24 * HOUR and self.routes:
            return
        try:
            self.routes, self.airports = parse_routes(get(STANDING + "routes.csv", 60), get(STANDING + "airports.csv", 60))
        except Exception as e:
            print("routes", type(e).__name__, e, flush=True)
            return
        self.at = now
        self.merge()
        self.save()

    def merge(self):
        for cs, v in self.learned.items():
            if v.get("stops") and cs not in self.routes:
                for a in v["stops"]:
                    self.airports.setdefault(a["icao"], {k: a[k] for k in ("code", "name", "lat", "lon", "tz")})
                self.routes[cs] = [a["icao"] for a in v["stops"]]

    def save(self):
        write("routes.json", {"at": self.at, "routes": self.routes, "airports": self.airports})

    def learn(self, planes, now, limit=4):
        """Look up airline flights near SDQ that the list does not know, a few each minute."""
        changed = False
        for cs in planes:
            if limit == 0:
                break
            if cs in self.routes or now - self.learned.get(cs, {}).get("at", 0) < 7 * 24 * HOUR:
                continue
            limit -= 1
            try:
                stops = lookup(cs)
            except Exception as e:
                print("lookup", cs, type(e).__name__, e, flush=True)
                continue
            # Remember flights that do not use SDQ too, so they are not asked about again.
            self.learned[cs] = {"at": now, "stops": stops if stops and "MDSD" in [a["icao"] for a in stops] else None}
            changed = True
        if changed:
            self.learned = {k: v for k, v in self.learned.items() if v["stops"] or now - v["at"] < 7 * 24 * HOUR}
            self.merge()
            write("learned.json", self.learned)
            self.save()

    def leg(self, cs, p):
        """The (origin, destination) at SDQ that fits where the plane is, or None."""
        stops = [self.airports[s] for s in self.routes.get(cs, [])]
        best = None
        for a, b in zip(stops, stops[1:]):
            if "SDQ" not in (a["code"], b["code"]):
                continue
            direct, via = miles(a, b), miles(a, p) + miles(p, b)
            if via < direct * 1.4 + 120 and (best is None or via - direct < best[0]):
                best = (via - direct, a, b)
        return best and best[1:]


# ---------------------------------------------------------------- positions

def positions(callsigns, active):
    """Latest position per callsign, and the airline callsigns near SDQ. Returns (planes, near, reached)."""
    planes, near, reached = {}, set(), False

    def ask(url, area=False):
        nonlocal reached
        try:
            found = json.loads(get(url)).get("ac") or []
            reached = True
        except Exception as e:
            print(url[:70], type(e).__name__, e, flush=True)
            found = []
        now = time.time()
        for p in found:
            cs = (p.get("flight") or "").strip()
            if p.get("lat") is None or p.get("lon") is None or not AIRLINE_CS.fullmatch(cs):
                continue
            out = {k: p[k] for k in ("r", "alt_baro", "gs", "track", "true_heading", "lat", "lon", "baro_rate") if k in p}
            out["t"] = int((now - p.get("seen_pos", 0)) * 1000)
            if cs not in planes or out["t"] > planes[cs]["t"]:
                planes[cs] = out
            if area:
                near.add(cs)
        time.sleep(1.1)          # both services allow one request a second

    callsigns = sorted(callsigns)
    for i in range(0, len(callsigns), 500):
        ask(FI + "v2/callsign/" + ",".join(callsigns[i:i + 500]))
    ask(FI + f"v3/lat/{SDQ['lat']}/lon/{SDQ['lon']}/dist/250", True)
    ask(LOL + f"point/{SDQ['lat']}/{SDQ['lon']}/250", True)
    for cs in [c for c in active if c not in planes][:8]:
        ask(LOL + "callsign/" + cs)
    return planes, near, reached


# ---------------------------------------------------------------- flights

def eta(p, to):
    """Estimated landing time from a position: distance at the current speed, plus time to slow down."""
    m = miles(p, to)
    return int(p["t"] + m / max((p.get("gs") or 0) * 1.15078, 130) * HOUR + 0.2 * HOUR * min(1, m / 100))


def new_flight(cs, p, leg):
    ground, alt = p.get("alt_baro") == "ground", p.get("alt_baro")
    if leg:
        a, b = leg
        # A plane parked at its destination has finished; one parked elsewhere is not on this route yet.
        if ground and miles(p, a) > 5:
            return None
    else:
        # No published route: only count it when it is clearly using SDQ's runway.
        if ground or not isinstance(alt, (int, float)) or alt > 5000 or miles(p, SDQ) > 12 or abs(p.get("baro_rate") or 0) < 400:
            return None
        a, b = (SDQ, None) if p["baro_rate"] > 0 else (None, SDQ)
    gone = 0
    if a and not ground:
        gone = miles(a, p) / max((p.get("gs") or 0) * 1.15078, 250) * HOUR
    date = datetime.fromtimestamp((p["t"] - gone) / 1000, ZoneInfo((a or SDQ)["tz"])).strftime("%Y-%m-%d")
    f = {"cs": cs, "date": date, "from": a, "to": b, "trail": [], "first": p["t"]}
    if a and not ground and miles(p, a) < 25:
        f["left"] = p["t"]
    return f


def update(f, p):
    """Apply a position to a flight."""
    if f.get("ac") and p["t"] <= f["ac"]["t"]:
        return
    prev = f.get("ac")
    pt, ground = [round(p["lat"], 3), round(p["lon"], 3)], p.get("alt_baro") == "ground"
    if not f["trail"] or f["trail"][-1] != pt:
        f["trail"].append(pt)
    f["ac"] = {**({"r": f["ac"]["r"]} if f.get("ac", {}).get("r") else {}), **p}
    if ground:
        if f["to"] and miles(p, f["to"]) < 5 and f.get("flew"):
            # After a gap in the signal, the estimate is closer to the real landing than the first ground report.
            gap = prev and p["t"] - prev["t"] > HOUR / 6 and prev.get("alt_baro") != "ground"
            f.update(landed=min(p["t"], eta(prev, f["to"])) if gap else p["t"], ended="landed")
    elif (p.get("gs") or 0) > 90:
        if f["from"] and not f.get("flew") and len(f["trail"]) > 1 and miles(p, f["from"]) < 25:
            f.setdefault("left", p["t"])
        f["flew"] = True


def close(f, now):
    """End a flight whose signal has gone for good."""
    p = f["ac"]
    quiet = now - p["t"]
    if f.get("ended") or not f.get("flew"):
        return
    if f["to"] and p.get("alt_baro") != "ground":
        alt, due = p.get("alt_baro"), eta(p, f["to"])
        if miles(p, f["to"]) < 15 and isinstance(alt, (int, float)) and alt < 4000 and quiet > 0.25 * HOUR:
            f.update(ended="probably landed", landedEst=due)
        elif now > due + 0.75 * HOUR and quiet > 0.75 * HOUR:
            f.update(ended="lost", landedEst=due)
    elif quiet > 2 * HOUR:
        f["ended"] = "lost"


def path(f):
    return f"flights/{f['date']}/{f['cs']}.json"


def import_old():
    """Turn the DM2363-only tracker's last save (position.json) into a normal flight, once."""
    old = read("position.json", None)
    if old is None:
        return None
    p, left = old.get("ac") or {}, old.get("events", {}).get("ewrLeft")
    f = None
    if p.get("flight", "").strip() == "DWI2363" and left:
        ewr = {"code": "EWR", "name": "Newark", "lat": 40.6925, "lon": -74.1687, "tz": "America/New_York"}
        # The old trail starts with the inbound flight; keep what follows the last point at Newark.
        at_gate = [i for i, (la, lo) in enumerate(old["trail"]) if miles({"lat": la, "lon": lo}, ewr) < 2]
        f = {"cs": "DWI2363", "date": datetime.fromtimestamp(left / 1000, ZoneInfo(ewr["tz"])).strftime("%Y-%m-%d"),
             "from": ewr, "to": SDQ, "trail": old["trail"][at_gate[-1] if at_gate else 0:], "first": left, "left": left,
             "flew": True, "ac": {k: v for k, v in p.items() if k != "flight"}}
        close(f, max(old["checkedAt"], eta(p, SDQ) + HOUR))
        if read(path(f), None) is None:
            write(path(f), f)
        else:
            f = None
    os.remove(os.path.join(DATA, "position.json"))
    return f


def summary(f):
    return {**{k: f[k] for k in ("cs", "date", "left", "landed", "landedEst", "ended", "ac") if k in f},
            "from": f["from"] and f["from"]["code"], "to": f["to"] and f["to"]["code"], "t": f["ac"]["t"]}


class Tracker:
    def __init__(self):
        self.open, self.recent = {}, {}
        for s in read("index.json", {}).get("flights", []):
            self.recent[(s["date"], s["cs"])] = s
            if not s.get("ended"):
                f = read(path(s), None)
                if f:
                    self.open[s["cs"]] = f
        f = import_old()
        if f:
            self.recent[(f["date"], f["cs"])] = summary(f)

    def step(self, planes, near, routes, now):
        for cs, p in planes.items():
            if now - p["t"] > 10 * 60_000:
                continue
            f = self.open.get(cs)
            if not f:
                leg = routes.leg(cs, p)
                if not leg and (cs in routes.routes or cs not in near):
                    continue
                past = max((s for s in self.recent.values() if s["cs"] == cs), key=lambda s: s["t"], default=None)
                if past and p["t"] - past["t"] < 4 * HOUR:
                    # The same flight again: pick it back up only if it was closed on a guess.
                    f = read(path(past), None) if past["ended"] != "landed" and p["t"] > past["t"] else None
                    if not f:
                        continue
                    f.pop("ended", None), f.pop("landedEst", None)
                else:
                    f = new_flight(cs, p, leg)
                    if not f or os.path.exists(os.path.join(DATA, path(f))):
                        continue
                self.open[cs] = f
            update(f, p)
        for cs, f in list(self.open.items()):
            if not f.get("flew") and now - f["ac"]["t"] > 3 * HOUR:
                # Parked and switched off without leaving. Forget it, so a late departure starts afresh.
                del self.open[cs]
                self.recent.pop((f["date"], cs), None)
                if os.path.exists(os.path.join(DATA, path(f))):
                    os.remove(os.path.join(DATA, path(f)))
                continue
            close(f, now)
            write(path(f), f)
            self.recent[(f["date"], cs)] = summary(f)
            if f.get("ended"):
                del self.open[cs]
        self.recent = {k: s for k, s in self.recent.items() if not s.get("ended") or now - s["t"] < 48 * HOUR}

    def save(self, now, reached):
        write("index.json", {"checkedAt": now, "reached": reached,
                             "flights": sorted(self.recent.values(), key=lambda s: -s["t"])})


def prune(now):
    root = os.path.join(DATA, "flights")
    oldest = (datetime.fromtimestamp(now / 1000, timezone.utc) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    for d in os.listdir(root) if os.path.isdir(root) else []:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", d) and d < oldest:
            shutil.rmtree(os.path.join(root, d))


def git(*a):
    return subprocess.run(["git", "-C", DATA, *a], capture_output=True, text=True)


def main(once=False):
    start, routes, tracker = time.time(), Routes(), Tracker()
    while True:
        began = time.time()
        routes.refresh(int(began * 1000))
        planes, near, reached = positions(set(routes.routes) | set(tracker.open), list(tracker.open))
        now = int(time.time() * 1000)
        routes.learn(sorted(near), now)
        tracker.step(planes, near, routes, now)
        tracker.save(now, reached)
        prune(now)
        err = ""
        if not once:
            git("add", "-A")
            git("commit", "--amend", "-qm", "Update flights")
            err = git("push", "-qf", "origin", "HEAD:data").stderr.strip()
        print(time.strftime("%H:%M:%S"), f"{len(planes)} planes, {len(tracker.open)} open", err, flush=True)
        if once or time.time() - start > RUN_FOR:
            return
        time.sleep(max(5, 60 - (time.time() - began)))


if __name__ == "__main__":
    main("--once" in sys.argv)
