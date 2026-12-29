"""Save the aircraft's position to the data branch once a minute until DM2363 lands."""
import json, math, os, subprocess, time, urllib.request

HEX = "0c43aa"
SDQ = (18.430, -69.669)
EWR = (40.693, -74.169)
STOP_AT = 1798552800   # 9:00 AM ET, Dec 29 2026
RUN_FOR = 5.4 * 3600   # stay inside one job's limit; the second job carries on
URLS = [f"https://api.adsb.lol/v2/hex/{HEX}", "https://api.adsb.lol/v2/callsign/DWI2363",
        f"https://api.airplanes.live/v2/hex/{HEX}", "https://api.airplanes.live/v2/callsign/DWI2363"]


def miles(a, b):
    p, q = math.radians(a[0]), math.radians(b[0])
    x = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 7917.5 * math.asin(math.sqrt(x))


def fetch():
    reached = False
    for url in URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "github.com/TineoC/flight-tracker"})
            with urllib.request.urlopen(req, timeout=12) as r:
                found = json.load(r).get("ac") or []
            reached = True
            for p in found:
                if p.get("lat") is not None:
                    keep = ("flight", "r", "alt_baro", "gs", "track", "true_heading", "lat", "lon")
                    out = {k: p[k] for k in keep if k in p}
                    out["t"] = int((time.time() - p.get("seen_pos", 0)) * 1000)
                    return out, True
        except Exception as e:
            print(url, type(e).__name__, e, flush=True)
        time.sleep(1)
    return None, reached


def git(*a, check=True):
    return subprocess.run(["git", "-C", "data", *a], check=check, capture_output=True, text=True)


def load():
    try:
        with open("data/position.json") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"ac": None, "trail": []}


def main():
    doc, start = load(), time.time()
    while not doc.get("ended"):
        began = time.time()
        ac, reached = fetch()
        if ac:
            pt = [round(ac["lat"], 3), round(ac["lon"], 3)]
            if not doc["trail"] or doc["trail"][-1] != pt:
                doc["trail"].append(pt)
            doc["ac"] = ac
            ev, here = doc.setdefault("events", {}), (ac["lat"], ac["lon"])
            down, flight = ac.get("alt_baro") == "ground", ac.get("flight", "").strip()
            if down and miles(here, EWR) < 5:
                ev.setdefault("ewrLanded", ac["t"])
            if not down and flight == "DWI2363" and ac.get("gs", 0) > 120:
                ev.setdefault("ewrLeft", ac["t"])
            if down and flight == "DWI2363" and miles(here, SDQ) < 5:
                ev.setdefault("sdqLanded", ac["t"])
        doc.update(checkedAt=int(time.time() * 1000), reached=reached)
        last = doc.get("ac")
        if last and last.get("flight", "").strip() == "DWI2363":
            near = miles((last["lat"], last["lon"]), SDQ)
            alt, age = last.get("alt_baro"), time.time() - last["t"] / 1000
            if near < 5 and alt == "ground":
                doc["ended"] = "landed"
            elif near < 15 and isinstance(alt, (int, float)) and alt < 3000 and age > 900:
                doc["ended"] = "probably landed"
        if time.time() > STOP_AT:
            doc["ended"] = doc.get("ended") or "time limit"
        with open("data/position.json", "w") as f:
            json.dump(doc, f, separators=(",", ":"))
        git("add", "position.json")
        git("commit", "--amend", "-qm", "Update position", check=False)
        push = git("push", "-qf", "origin", "HEAD:data", check=False)
        print(time.strftime("%H:%M:%S"), ac, doc.get("ended"), push.stderr.strip(), flush=True)
        if time.time() - start > RUN_FOR:
            return
        time.sleep(max(5, 60 - (time.time() - began)))


main()
