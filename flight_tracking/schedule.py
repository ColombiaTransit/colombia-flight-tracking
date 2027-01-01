"""Scheduled flights from the domestic flights GTFS feed."""
import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

BOGOTA = timezone(timedelta(hours=-5))  # Colombia has no daylight saving time


@dataclass(frozen=True)
class Flight:
    day: str          # service date, YYYY-MM-DD
    trip_id: str
    airline: str      # IATA code, e.g. AV
    number: int
    origin: str
    destination: str
    departure: float  # unix time
    arrival: float
    from_pos: tuple   # (lat, lon)
    to_pos: tuple

    @property
    def key(self):
        return self.day, self.trip_id

    @property
    def name(self):
        return f"{self.airline} {self.number}"


def _seconds(text):
    h, m, s = text.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


class Schedule:
    def __init__(self, path):
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())

            def read(name, required=True):
                if not required and name not in names:
                    return []
                with archive.open(name) as f:
                    return list(csv.DictReader(io.TextIOWrapper(f, "utf-8-sig")))

            self._calendar = read("calendar.txt", False)
            self._exceptions = {}
            for row in read("calendar_dates.txt", False):
                self._exceptions.setdefault(row["date"], []).append((row["service_id"], row["exception_type"]))
            stops = {r["stop_id"]: r for r in read("stops.txt")}
            times = {}
            for row in read("stop_times.txt"):
                times.setdefault(row["trip_id"], []).append(row)
            self._trips = []
            for trip in read("trips.txt"):
                name = re.fullmatch(r"(\w\w) ?(\d+)", trip["trip_short_name"])
                rows = sorted(times.get(trip["trip_id"], []), key=lambda r: int(r["stop_sequence"]))
                if not name or len(rows) < 2:
                    continue
                first, last = stops[rows[0]["stop_id"]], stops[rows[-1]["stop_id"]]
                self._trips.append((
                    trip["service_id"], trip["trip_id"], name[1], int(name[2]),
                    first["stop_id"][:3], last["stop_id"][:3],  # BOG or BOG_FLIGHTS
                    _seconds(rows[0]["departure_time"]), _seconds(rows[-1]["arrival_time"]),
                    (float(first["stop_lat"]), float(first["stop_lon"])),
                    (float(last["stop_lat"]), float(last["stop_lon"]))))
        self._days = {}

    def _services(self, date):
        day, weekday = date.strftime("%Y%m%d"), ("monday", "tuesday", "wednesday", "thursday",
                                                 "friday", "saturday", "sunday")[date.weekday()]
        active = {r["service_id"] for r in self._calendar
                  if r["start_date"] <= day <= r["end_date"] and r[weekday] == "1"}
        for service, kind in self._exceptions.get(day, []):
            (active.add if kind == "1" else active.discard)(service)
        return active

    def flights(self, date):
        """All flights of a service date."""
        if date not in self._days:
            midnight = datetime(date.year, date.month, date.day, tzinfo=BOGOTA).timestamp()
            services = self._services(date)
            if len(self._days) > 10:
                self._days.clear()
            self._days[date] = [
                Flight(date.isoformat(), trip, airline, number, origin, destination,
                       midnight + departure, midnight + arrival, a, b)
                for service, trip, airline, number, origin, destination, departure, arrival, a, b in self._trips
                if service in services]
        return self._days[date]

    def around(self, now):
        """Flights of yesterday, today and tomorrow (service dates in Bogotá)."""
        today = datetime.fromtimestamp(now, BOGOTA).date()
        return [f for d in (-1, 0, 1) for f in self.flights(today + timedelta(days=d))]
