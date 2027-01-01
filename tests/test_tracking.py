import csv
import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from flight_tracking import geo, sources, web
from flight_tracking.matching import Matcher, parse
from flight_tracking.monitor import Monitor
from flight_tracking.schedule import BOGOTA, Schedule

DAY = date(2027, 1, 1)  # a Friday


def at(clock):
    h, m = map(int, clock.split(":"))
    return datetime(2027, 1, 1, h, m, tzinfo=BOGOTA).timestamp()


def make_feed(path):
    files = {
        "stops.txt": "stop_id,stop_lat,stop_lon\nBOG_FLIGHTS,4.70,-74.14\nMDE_FLIGHTS,6.17,-75.43\n"
                     "CTG_FLIGHTS,10.45,-75.51\nCLO,3.54,-76.38\n",
        "trips.txt": "route_id,service_id,trip_id,trip_short_name\n"
                     "r,fri,AV9373,AV 9373\nr,fri,AV33,AV 33\nr,sat,AV50,AV 50\nr,gone,AV60,AV 60\nr,extra,LA4394,LA 4394\n"
                     "r,fri,AV9500,AV 9500\nr,fri,JA5429,JA 5429\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                        "fri,0,0,0,0,1,0,0,20261127,20270105\nsat,0,0,0,0,0,1,0,20261127,20270105\n"
                        "gone,0,0,0,0,1,0,0,20261127,20270105\n",
        "calendar_dates.txt": "service_id,date,exception_type\ngone,20270101,2\nextra,20270101,1\n",
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                          "AV9373,06:50:00,06:50:00,CTG_FLIGHTS,1\nAV9373,08:05:00,08:05:00,MDE_FLIGHTS,2\n"
                          "AV33,23:30:00,23:30:00,BOG_FLIGHTS,1\nAV33,24:30:00,24:30:00,MDE_FLIGHTS,2\n"
                          "AV50,07:00:00,07:00:00,BOG_FLIGHTS,1\nAV50,08:00:00,08:00:00,MDE_FLIGHTS,2\n"
                          "AV60,07:00:00,07:00:00,BOG_FLIGHTS,1\nAV60,08:00:00,08:00:00,MDE_FLIGHTS,2\n"
                          "LA4394,07:00:00,07:00:00,CTG_FLIGHTS,1\nLA4394,08:25:00,08:25:00,BOG_FLIGHTS,2\n"
                          "AV9500,07:10:00,07:10:00,BOG_FLIGHTS,1\nAV9500,08:10:00,08:10:00,CLO,2\n"
                          "JA5429,06:55:00,06:55:00,CTG_FLIGHTS,1\nJA5429,08:14:00,08:14:00,MDE_FLIGHTS,2\n",
    }
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)


def plane(callsign, lat, lon, track=None, hex_="abc123", when=None, ground=False):
    return {"hex": hex_, "callsign": callsign, "registration": None, "type": "A320", "lat": lat, "lon": lon,
            "altitude_ft": 30000, "on_ground": ground, "speed_kt": 400, "track": track, "time": when or time.time()}


class Fake:
    def __init__(self, name, interval=60):
        self.name, self.interval = name, interval


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.feed = Path(folder.name) / "feed.zip"
        make_feed(self.feed)


class GeoTest(unittest.TestCase):
    def test_circles_cover_colombia(self):
        points = [(y, x) for x, y in geo.OUTLINE["mainland"] + geo.OUTLINE["islands"]]
        points += [(a / 4, b / 4) for a in range(-18, 56) for b in range(-330, -264) if geo.in_colombia(a / 4, b / 4)]
        self.assertGreater(len(points), 1000)
        for p in points:
            self.assertTrue(any(geo.distance_km(*p, *c) < sources.RADIUS_NM * 1.852 for c in sources.CIRCLES), p)

    def test_border(self):
        for name, lat, lon, inside in (("Bogotá", 4.7, -74.1, True), ("San Andrés", 12.58, -81.7, True),
                                       ("Leticia", -4.198, -69.941, True), ("Cartagena", 10.446, -75.516, True), ("Caracas", 10.5, -66.9, False),
                                       ("Quito", -0.2, -78.5, False), ("Panamá", 9.0, -79.5, False)):
            self.assertEqual(geo.in_colombia(lat, lon), inside, name)


class ScheduleTest(Base):
    def test_calendar_and_times(self):
        flights = {f.trip_id: f for f in Schedule(self.feed).flights(DAY)}
        self.assertEqual(set(flights), {"AV9373", "AV33", "LA4394", "AV9500", "JA5429"})
        self.assertEqual((flights["AV9373"].origin, flights["AV9373"].destination), ("CTG", "MDE"))
        self.assertEqual(flights["AV9373"].departure, at("06:50"))
        self.assertEqual(flights["AV33"].arrival, at("23:30") + 3600)


class MatchTest(Base):
    def setUp(self):
        super().setUp()
        self.flights = Schedule(self.feed).around(at("07:30"))

    def one(self, matcher, p, clock="07:30"):
        flight, method = matcher.match([p], self.flights, at(clock)).get(p["hex"], (None, None))
        return flight and flight.trip_id, method

    def test_parse(self):
        self.assertEqual(parse("AVA9373"), ("AV", 9373))
        self.assertEqual(parse("AVA033"), ("AV", 33))
        self.assertEqual(parse("AVR4828"), ("AV", 4828))
        self.assertEqual(parse("AVA94Y"), ("AV", None))
        self.assertIsNone(parse("CMP123"))
        self.assertIsNone(parse(""))

    def test_number(self):
        self.assertEqual(self.one(Matcher(), plane("AVA9373", 8, -75.5)), ("AV9373", "number"))
        self.assertEqual(self.one(Matcher(), plane("AVA9373", 8, -75.5), "18:00"), (None, None))

    def test_route_needs_three_rounds(self):
        m, p = Matcher(), plane("JEC9X", 8, -75.5, 180)
        self.assertEqual([self.one(m, p)[0] for _ in range(3)], [None, None, "JA5429"])
        self.assertEqual(self.one(m, p), ("JA5429", "route"))

    def test_route_rejects(self):
        for p in (plane("JEC9X", 4, -73, 180), plane("JEC9X", 8, -75.5, 0), plane("CMP9X", 8, -75.5, 180),
                  plane("JEC777", 8, -75.5, 180)):
            m = Matcher()
            self.assertEqual([self.one(m, p)[0] for _ in range(4)], [None] * 4, p)

    def test_route_not_when_claimed_by_number(self):
        m = Matcher()
        both = [plane("JEC5429", 8, -75.5, 180, "a"), plane("JEC9X", 8.1, -75.5, 180, "b")]
        for _ in range(4):
            found = m.match(both, self.flights, at("07:30"))
        self.assertEqual(set(found), {"a"})


class SourceTest(unittest.TestCase):
    ROW = {"hex": "ad5273", "flight": "AVA033  ", "r": "N958AV", "t": "A320", "alt_baro": 29925, "gs": 441.4,
           "track": 12.5, "lat": 6.86, "lon": -75.62, "seen_pos": 0.9}

    def test_readsb(self):
        p = sources.from_readsb(self.ROW, 1000)
        self.assertEqual((p["callsign"], p["altitude_ft"], p["time"]), ("AVA033", 29925, 999.1))
        self.assertTrue(sources.from_readsb({**self.ROW, "alt_baro": "ground"}, 0)["on_ground"])
        self.assertEqual(sources.from_readsb({k: v for k, v in self.ROW.items() if k != "flight"}, 0)["callsign"], "")
        self.assertIsNone(sources.from_readsb({**self.ROW, "seen_pos": 90}, 1000))
        self.assertIsNone(sources.from_readsb({"hex": "a"}, 1000))

    def test_opensky(self):
        row = ["0aca5d", "AVA188  ", "Colombia", 990, 995, -74.1, 4.6, 3300.0, False, 100.0, 20.0, 0, None, 3400, "1", False, 0]
        p = sources.from_opensky(row, 1000)
        self.assertEqual((p["lat"], p["altitude_ft"], p["speed_kt"]), (4.6, 10827, 194.4))
        self.assertIsNone(sources.from_opensky(row, 2000))

    def test_circles_poll(self):
        with mock.patch.object(sources, "fetch", return_value={"ac": [self.ROW]}) as fetch:
            planes = sources.Circles("x", "u/{lat}/{lon}/{radius}", 60, 0).poll()
        self.assertEqual((len(planes), fetch.call_count), (1, len(sources.CIRCLES)))
        self.assertEqual(fetch.call_args_list[0].args[0], "u/{}/{}/250".format(*sources.CIRCLES[0]))

    def test_http_error_keeps_retry_after(self):
        error = urllib.error.HTTPError("u", 429, "", {"Retry-After": "300"}, None)
        with mock.patch("urllib.request.urlopen", side_effect=error), self.assertRaises(sources.SourceError) as caught:
            sources.fetch("https://example.org")
        self.assertEqual(caught.exception.retry_after, 300)

    def test_opensky_box(self):
        box = sources.OpenSky.BOX
        self.assertLessEqual((box["lamax"] - box["lamin"]) * (box["lomax"] - box["lomin"]), 400)

    def test_build(self):
        built = sources.build({"SOURCES": "adsb.lol, opensky", "ADSBLOL_SECONDS": "1"})
        self.assertEqual([(s.name, s.interval) for s in built], [("adsb.lol", 30), ("opensky", 720)])
        with self.assertRaises(SystemExit):
            sources.build({"SOURCES": "adsb.lool"})


class MonitorTest(Base):
    def setUp(self):
        super().setUp()
        self.a, self.b = Fake("adsb.lol"), Fake("opensky", 720)
        self.monitor = Monitor([self.a, self.b], self.feed, ":memory:")
        self.addCleanup(self.monitor.store.close)

    def morning(self):
        """adsb.lol works all morning, OpenSky only after 08:10."""
        m = self.monitor
        for minute in range(0, 120):
            now, planes = at("06:30") + minute * 60, []
            if 20 <= minute <= 95:
                part = (minute - 20) / 75
                planes.append(plane("AVA9373", 10.45 - 4.28 * part, -75.5, 180, "a1", now))
            if 40 <= minute < 50:
                planes.append(plane("AVA777", 5, -74, 180, "a2", now))
                planes.append(plane("", 5, -73, 180, "a3", now))
                planes.append(plane("CMP100", 9.0, -79.5, 180, "a4", now))  # Panama
            m.handle(self.a, planes, now)
            if now >= at("08:10") and minute % 12 == 0:
                m.handle(self.b, [], now)

    def test_report(self):
        self.morning()
        now = at("08:29")
        rows = {r["trip_id"]: r for r in self.monitor.flights("2027-01-01", now)}
        cell = rows["AV9373"]["sources"]["adsb.lol"]
        self.assertTrue(cell["measured"] and cell["seen"])
        self.assertEqual((cell["method"], cell["positions"]), ("number", 76))
        self.assertLess(cell["origin_km"], 30)
        self.assertFalse(rows["AV9373"]["sources"]["opensky"]["measured"])
        self.assertFalse(rows["AV33"]["sources"]["adsb.lol"]["measured"])  # still to come
        r = self.monitor.report("2027-01-01", now)
        self.assertEqual(r["scheduled"], 5)
        total = r["sources"]["adsb.lol"]["total"]
        self.assertEqual((total["measured"], total["seen"], total["seen_by_any"]), (4, 1, 1))
        self.assertEqual(r["sources"]["adsb.lol"]["departures"]["CTG"], {"measured": 3, "seen": 1, "seen_near": 1})
        self.assertEqual(r["sources"]["opensky"]["total"]["measured"], 0)
        self.assertEqual([(u["callsign"], u["positions"]) for u in r["unmatched"]], [("AVA777", 10)])

    def test_merge_newest_position(self):
        now = at("07:30")
        self.monitor.handle(self.a, [{**plane("AVA9373", 8, -75.5, 180, "a1", now - 5), "registration": "N1"}], now)
        self.monitor.handle(self.b, [plane("AVA9373", 7.9, -75.5, 180, "a1", now)], now)
        (p,) = self.monitor.aircraft(now)
        self.assertEqual((p["lat"], p["registration"], p["flight"], p["sources"]),
                         (7.9, "N1", "AV 9373", ["adsb.lol", "opensky"]))
        self.assertEqual(self.monitor.aircraft(now + 600), [])

    def test_broken_feed_keeps_schedule(self):
        self.feed.write_bytes(b"half")
        self.monitor.load_schedule()
        self.assertIsNotNone(self.monitor.schedule)
        empty = Monitor([self.a], "/does/not/exist.zip", ":memory:")
        self.addCleanup(empty.store.close)
        empty.handle(self.a, [plane("AVA9373", 8, -75.5)], time.time())
        self.assertEqual(empty.report()["scheduled"], 0)

    def test_prune(self):
        self.morning()
        self.monitor.store.prune("2027-06-01", 60)
        self.assertEqual(self.monitor.store._rows("SELECT * FROM polls") + self.monitor.store._rows("SELECT * FROM sightings"), [])

    def test_backoff_and_recovery(self):
        class Flaky(Fake):
            polls = 0

            def poll(self):
                self.polls += 1
                if self.polls == 1:
                    raise sources.SourceError("HTTP 429", 500)
                if self.polls == 2:
                    raise RuntimeError("bug")
                return []

        source, waits = Flaky("adsb.lol"), []
        stop = mock.Mock(is_set=lambda: len(waits) >= 3, wait=waits.append)
        with self.assertLogs("monitor", "WARNING"):
            self.monitor.run_source(source, stop)
        self.assertEqual([round(w, -1) for w in waits], [500, 240, 60])
        self.assertEqual(self.monitor.status["adsb.lol"]["errors"], 2)
        self.assertTrue(self.monitor.status["adsb.lol"]["ok"])

    def test_web(self):
        now = time.time()
        self.monitor.handle(self.a, [plane('AVA1<"', 4.7, -74.1, 90, "a1", now)], now)
        server = web.serve(self.monitor, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path):
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}{path}") as answer:
                return answer.read().decode()

        self.assertIn("<title>", get("/"))
        self.assertTrue(json.loads(get("/health"))["schedule"])
        feature = json.loads(get("/aircraft.geojson"))["features"][0]
        self.assertEqual(feature["geometry"]["coordinates"], [-74.1, 4.7])
        text = get("/metrics")
        self.assertIn('flight_tracking_source_up{source="adsb.lol"} 1', text)
        self.assertIn('flight_tracking_aircraft{scheduled="no"} 1', text)
        rows = list(csv.DictReader(io.StringIO(get("/flights.csv?date=2027-01-01"))))
        self.assertEqual((len(rows), rows[0]["departure"]), (5, "2027-01-01T06:50:00-05:00"))
        json.loads(get("/report.json")), json.loads(get("/flights.json")), json.loads(get("/outline.json"))
        for path, code in (("/x", 404), ("/report.json?date=x", 400), ("/report.json?date=2027-13-01", 400)):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                get(path)
            self.assertEqual(caught.exception.code, code)


if __name__ == "__main__":
    unittest.main()
