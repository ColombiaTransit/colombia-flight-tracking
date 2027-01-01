"""SQLite: when each source was polled and which scheduled flights it saw.

Only scheduled airline flights are stored, no private or military aircraft and no position history.
"""
import sqlite3
import threading
from datetime import date, timedelta

from .geo import distance_km

NEAR_KM = 30        # "seen at the airport"
MEASURED = 0.5      # a flight counts for a source after half of the expected rounds during the flight

SCHEMA = """
CREATE TABLE IF NOT EXISTS polls (source TEXT, time REAL, interval REAL, aircraft INT, PRIMARY KEY (source, time));
CREATE TABLE IF NOT EXISTS sightings (
  day TEXT, trip_id TEXT, source TEXT, method TEXT, callsign TEXT, hex TEXT, registration TEXT,
  first REAL, last REAL, positions INT, origin_km REAL, destination_km REAL,
  PRIMARY KEY (day, trip_id, source));
CREATE TABLE IF NOT EXISTS unmatched (
  day TEXT, callsign TEXT, source TEXT, first REAL, last REAL, positions INT,
  PRIMARY KEY (day, callsign, source));
"""


class Store:
    def __init__(self, path):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.Lock()

    def close(self):
        self._db.close()

    def save(self, source, now, day, interval, count, seen, unmatched):
        """One round: seen = [(flight, method, aircraft)], unmatched = [aircraft of our airlines]."""
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO polls VALUES (?,?,?,?)", (source, now, interval, count))
            for flight, method, p in seen:
                self._db.execute(
                    """INSERT INTO sightings VALUES (?,?,?,?,?,?,?,?,?,1,?,?)
                    ON CONFLICT DO UPDATE SET
                      method=CASE WHEN method='number' THEN method ELSE excluded.method END,
                      callsign=excluded.callsign, hex=excluded.hex,
                      registration=coalesce(excluded.registration, registration),
                      first=min(first, excluded.first), last=max(last, excluded.last), positions=positions+1,
                      origin_km=min(origin_km, excluded.origin_km),
                      destination_km=min(destination_km, excluded.destination_km)""",
                    (flight.day, flight.trip_id, source, method, p["callsign"], p["hex"], p["registration"],
                     p["time"], p["time"],
                     round(distance_km(*flight.from_pos, p["lat"], p["lon"]), 1),
                     round(distance_km(*flight.to_pos, p["lat"], p["lon"]), 1)))
            for p in unmatched:
                self._db.execute(
                    """INSERT INTO unmatched VALUES (?,?,?,?,?,1) ON CONFLICT DO UPDATE SET
                    first=min(first, excluded.first), last=max(last, excluded.last), positions=positions+1""",
                    (day, p["callsign"], source, p["time"], p["time"]))

    def prune(self, today, keep_days):
        limit = date.fromisoformat(today) - timedelta(days=keep_days)
        with self._lock, self._db:
            self._db.execute("DELETE FROM sightings WHERE day < ?", (limit.isoformat(),))
            self._db.execute("DELETE FROM unmatched WHERE day < ?", (limit.isoformat(),))
            self._db.execute("DELETE FROM polls WHERE time < unixepoch(?)", (limit.isoformat(),))

    def _rows(self, query, *args):
        with self._lock:
            return [dict(r) for r in self._db.execute(query, args)]

    def unmatched(self, day):
        return self._rows("SELECT * FROM unmatched WHERE day=? ORDER BY callsign, source", day)

    def flights(self, day, flights, sources, now):
        """Every flight of a day with, per source, whether it was measured and what was seen."""
        seen = {}
        for row in self._rows("SELECT * FROM sightings WHERE day=?", day):
            seen.setdefault(row["trip_id"], {})[row["source"]] = row
        polls = {s: [] for s in sources}
        if flights:
            for row in self._rows("SELECT source, time, interval FROM polls WHERE time BETWEEN ? AND ?",
                                  min(f.departure for f in flights), max(f.arrival for f in flights)):
                if row["source"] in polls:
                    polls[row["source"]].append((row["time"], row["interval"]))
        result = []
        for f in sorted(flights, key=lambda f: (f.departure, f.trip_id)):
            per_source = {}
            for source in sources:
                rounds = [i for t, i in polls[source] if f.departure <= t <= f.arrival]
                enough = sum(rounds) >= MEASURED * (f.arrival - f.departure)
                row = seen.get(f.trip_id, {}).get(source)
                per_source[source] = {"measured": bool(f.arrival <= now and enough), "seen": row is not None,
                                      **({k: row[k] for k in ("method", "callsign", "hex", "registration", "first",
                                                              "last", "positions", "origin_km", "destination_km")}
                                         if row else {})}
            result.append({"day": f.day, "flight": f.name, "trip_id": f.trip_id, "airline": f.airline,
                           "origin": f.origin, "destination": f.destination,
                           "departure": f.departure, "arrival": f.arrival, "sources": per_source})
        return result


def report(rows, sources):
    """Counts per source, in total and per airline and airport. Only flights that the source measured."""
    def empty():
        return {"measured": 0, "seen": 0, "seen_by_number": 0, "seen_by_any": 0}

    out = {s: {"total": {**empty(), "positions": 0}, "airlines": {}, "departures": {}, "arrivals": {}}
           for s in sources}
    for row in rows:
        anyone = any(row["sources"][s]["seen"] for s in sources)
        for s in sources:
            cell = row["sources"][s]
            if not cell["measured"]:
                continue
            total = out[s]["total"]
            total["positions"] += cell.get("positions", 0)
            for group in (total, out[s]["airlines"].setdefault(row["airline"], empty())):
                group["measured"] += 1
                group["seen"] += cell["seen"]
                group["seen_by_number"] += cell.get("method") == "number"
                group["seen_by_any"] += anyone
            for side, field, near in (("departures", "origin", "origin_km"), ("arrivals", "destination", "destination_km")):
                airport = out[s][side].setdefault(row[field], {"measured": 0, "seen": 0, "seen_near": 0})
                airport["measured"] += 1
                airport["seen"] += cell["seen"]
                airport["seen_near"] += cell["seen"] and cell[near] <= NEAR_KM
    return out
