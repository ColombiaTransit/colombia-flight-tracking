"""Polls the sources, matches the aircraft with the schedule and keeps the current picture."""
import logging
import os
import threading
import time
from datetime import date, datetime

from . import geo
from .matching import Matcher, parse
from .schedule import BOGOTA, Schedule
from .sources import ATTRIBUTION, SourceError
from .store import Store, report

log = logging.getLogger("monitor")
MAX_BACKOFF = 3600
RETRY = 120  # first wait after an error; doubles each time


def bogota_day(now):
    return datetime.fromtimestamp(now, BOGOTA).date().isoformat()


class Monitor:
    def __init__(self, sources, gtfs_path, database, keep_days=60):
        self.sources = sources
        self.store = Store(database)
        self.keep_days = keep_days
        self._gtfs_path, self._gtfs_stamp, self.schedule = gtfs_path, None, None
        self._matcher = Matcher()
        self._lock = threading.Lock()
        self.status = {s.name: {"ok": False, "last_success": None, "last_error": None, "errors": 0,
                                "rounds": 0, "aircraft": 0} for s in sources}
        self._latest = {}   # source -> (time, [aircraft over Colombia or on a scheduled flight])
        self._threads = []
        self._pruned = None
        self._report_cache = {}
        self.load_schedule()

    def load_schedule(self):
        """Loads the feed again when the file has changed; keeps the old one on an error."""
        try:
            stat = os.stat(self._gtfs_path)
            stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if stamp == self._gtfs_stamp:
                return
            self.schedule = Schedule(self._gtfs_path)
            self._gtfs_stamp = stamp
            self._report_cache = {}
            log.info("schedule loaded: %d flights today", len(self.schedule.flights(date.fromisoformat(bogota_day(time.time())))))
        except Exception as error:  # missing or half-written file: try again next round
            log.warning("schedule not loaded from %s: %s", self._gtfs_path, error)

    def handle(self, source, aircraft, now):
        """One successful round of one source."""
        with self._lock:
            self.load_schedule()
            flights = self.schedule.around(now) if self.schedule else []
            found = self._matcher.match(aircraft, flights, now)
            current, seen, unmatched = [], [], []
            for plane in aircraft:
                inside = geo.in_colombia(plane["lat"], plane["lon"])
                flight, method = found.get(plane["hex"], (None, None))
                if flight:
                    seen.append((flight, method, plane))
                elif inside and parse(plane["callsign"]):
                    unmatched.append(plane)
                if inside or flight:
                    current.append({**plane, "in_colombia": inside, "flight": flight, "method": method})
            day = bogota_day(now)
            self.store.save(source.name, now, day, source.interval, len(current), seen, unmatched)
            self._latest[source.name] = (now, current)
            self.status[source.name].update(ok=True, last_success=now, last_error=None,
                                            rounds=self.status[source.name]["rounds"] + 1, aircraft=len(current))
            if self._pruned != day:
                self.store.prune(day, self.keep_days)
                self._pruned = day
        return current

    def run_source(self, source, stop):
        failures = 0
        while not stop.is_set():
            started = time.time()
            try:
                self.handle(source, source.poll(), time.time())
                failures, wait = 0, source.interval
            except Exception as error:
                expected = isinstance(error, SourceError)
                failures += 1
                wait = min(MAX_BACKOFF, max(source.interval, RETRY * 2 ** (failures - 1)))
                wait = max(wait, getattr(error, "retry_after", None) or 0)
                status = self.status[source.name]
                status.update(ok=False, last_error=str(error), errors=status["errors"] + 1)
                log.warning("%s: %s; next try in %d s", source.name, error, wait, exc_info=not expected)
            stop.wait(max(1, started + wait - time.time()))

    def start(self, stop):
        for source in self.sources:
            thread = threading.Thread(target=self.run_source, args=(source, stop), name=source.name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def alive(self):
        return all(t.is_alive() for t in self._threads)

    @property
    def names(self):
        return [s.name for s in self.sources]

    def aircraft(self, now=None):
        """Current aircraft of all sources together; the newest position wins."""
        now = now or time.time()
        merged = {}
        with self._lock:
            latest = dict(self._latest)
        for source, (_, planes) in latest.items():
            for p in planes:
                if now - p["time"] > 180:
                    continue
                old = merged.get(p["hex"])
                names = (old["sources"] if old else []) + [source]
                best = p if not old or p["time"] > old["time"] else old
                other = old if best is p else p
                item = {**best, "sources": names}
                for key in ("registration", "type", "callsign", "flight", "method"):
                    item[key] = best[key] or (other or {}).get(key)
                merged[p["hex"]] = item
        out = []
        for p in sorted(merged.values(), key=lambda p: (p["callsign"] or "~", p["hex"])):
            f = p.pop("flight")
            out.append({**p, "flight": f and f.name, "airline": f and f.airline, "origin": f and f.origin,
                        "destination": f and f.destination, "trip_id": f and f.trip_id,
                        "departure": f and f.departure, "arrival": f and f.arrival})
        return out

    def flights(self, day=None, now=None):
        now = now or time.time()
        day = day or bogota_day(now)
        with self._lock:
            flights = self.schedule.flights(date.fromisoformat(day)) if self.schedule else []
        return self.store.flights(day, flights, self.names, now)

    def report(self, day=None, now=None):
        """Coverage of a day; cached for a minute because Prometheus and the page both ask for it."""
        now = now or time.time()
        day = day or bogota_day(now)
        cached = self._report_cache.get(day)
        if not cached or now - cached[0] > 60:
            rows = self.flights(day, now)
            if len(self._report_cache) > 10:
                self._report_cache = {}
            cached = self._report_cache[day] = (now, {
                "day": day, "scheduled": len(rows), "sources": report(rows, self.names),
                "unmatched": self.store.unmatched(day)})
        return cached[1]

    def attribution(self):
        return [{"source": n, "text": ATTRIBUTION[n][0], "url": ATTRIBUTION[n][1]} for n in self.names]
