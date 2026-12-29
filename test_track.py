"""Run with: python3 -m unittest"""
import tempfile, unittest
import track

EWR = {"code": "EWR", "name": "Newark", "lat": 40.6925, "lon": -74.1687, "tz": "America/New_York"}
H, T0 = track.HOUR, 1798529400000     # 2:30 AM in Newark, Dec 29 2026


def pos(frac, t, alt=37000, gs=480, **k):
    a, b = EWR, track.SDQ
    return {"lat": a["lat"] + (b["lat"] - a["lat"]) * frac, "lon": a["lon"] + (b["lon"] - a["lon"]) * frac,
            "alt_baro": alt, "gs": gs, "t": int(t), **k}


class Flights(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        track.DATA = self.tmp.name
        self.routes = track.Routes()
        self.routes.airports = {"KEWR": EWR, "MDSD": track.SDQ}
        self.routes.routes = {"DWI2363": ["KEWR", "MDSD"]}
        self.t = track.Tracker()

    def step(self, p, now=None, cs="DWI2363", near=()):
        now = now or p["t"]
        self.t.step({cs: p} if p else {}, set(near), self.routes, now)
        self.t.save(now, True)

    def file(self, date="2026-12-29", cs="DWI2363"):
        return track.read(f"flights/{date}/{cs}.json", None)

    def test_whole_flight(self):
        self.step(pos(0, T0, "ground", 10))
        self.step(pos(.01, T0 + 60000, 2000, 200))
        self.step(pos(.5, T0 + 2 * H))
        self.step(pos(.999, T0 + 3.5 * H, 300, 130))
        self.step(pos(1, T0 + 3.5 * H + 60000, "ground", 60))
        f = self.file()
        self.assertEqual((f["ended"], f["left"], f["landed"]), ("landed", T0 + 60000, T0 + 3.5 * H + 60000))
        self.step(pos(1, T0 + 3.6 * H, "ground", 0))
        self.assertEqual(self.t.open, {})
        self.assertEqual(len(self.t.recent), 1)

    def test_signal_lost_over_ocean_then_seen_on_ground(self):
        self.step(pos(.6, T0 + 2 * H))
        last = pos(.6, T0 + 2 * H)
        due = track.eta(last, track.SDQ)
        self.step(None, due + H // 2)
        self.assertNotIn("ended", self.file())
        self.step(None, due + H)
        self.assertEqual((self.file()["ended"], self.file()["landedEst"]), ("lost", due))
        self.step(pos(1, due + 1.1 * H, "ground", 0))
        self.assertEqual((self.file()["ended"], self.file()["landed"]), ("landed", due))
        self.assertNotIn("landedEst", self.file())

    def test_restart_keeps_open_flights(self):
        self.step(pos(.3, T0 + H))
        self.t = track.Tracker()
        self.step(pos(.4, T0 + 1.3 * H))
        self.assertEqual(len(self.file()["trail"]), 2)

    def test_date_is_departure_date_at_origin(self):
        late = T0 - 3.5 * H                        # 11:00 PM on Dec 28 in Newark, already Dec 29 in Santo Domingo + UTC
        self.step(pos(.5, late + 1.8 * H))         # first seen after midnight
        self.assertIsNotNone(self.file("2026-12-28"))

    def test_next_day_is_a_new_flight(self):
        self.step(pos(.5, T0))
        self.step(None, T0 + 6 * H)
        self.step(pos(.5, T0 + 24 * H))
        self.assertEqual({k[0] for k in self.t.recent}, {"2026-12-29", "2026-12-30"})

    def test_parked_flight_that_leaves_late(self):
        self.step(pos(0, T0, "ground", 0))
        self.step(None, T0 + 3.1 * H)
        self.assertIsNone(self.file())
        self.step(pos(.01, T0 + 5 * H, 3000, 250))
        self.assertEqual(self.file()["left"], T0 + 5 * H)

    def test_unlisted_flight_only_when_using_sdq(self):
        up = {**pos(.99, T0, 3000, 200), "lat": 18.45, "lon": -69.7, "baro_rate": 1500}
        self.step(up, cs="XYZ12", near=["XYZ12"])
        self.assertEqual(self.file(cs="XYZ12")["from"]["code"], "SDQ")
        self.step(pos(.9, T0), cs="XYZ13", near=["XYZ13"])
        self.assertIsNone(self.file(cs="XYZ13"))

    def test_plane_far_off_its_listed_route_is_ignored(self):
        self.step({**pos(.5, T0), "lon": -118})
        self.assertEqual(self.t.open, {})

    def test_import_old_tracker(self):
        track.write("position.json", {"checkedAt": T0 + 5 * H, "events": {"ewrLeft": T0},
                    "trail": [[37, -78], [40.69, -74.17], [40.0, -74.4], [27, -76]],
                    "ac": {**pos(.6, T0 + 2 * H), "flight": "DWI2363 ", "r": "HI1118"}})
        self.t = track.Tracker()
        self.step(None, T0 + 6 * H)
        self.assertEqual((self.file()["ended"], len(self.file()["trail"])), ("lost", 3))
        self.assertIsNone(track.read("position.json", None))
        self.assertEqual(track.read("index.json", {})["flights"][0]["cs"], "DWI2363")

    def test_prune(self):
        track.write("flights/2026-11-01/A.json", {}), track.write("flights/2026-12-20/A.json", {})
        track.prune(T0)
        self.assertIsNone(track.read("flights/2026-11-01/A.json", None))
        self.assertIsNotNone(track.read("flights/2026-12-20/A.json", None))


if __name__ == "__main__":
    unittest.main()
