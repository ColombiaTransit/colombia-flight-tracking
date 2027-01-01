"""Which scheduled flight is this aircraft?

1. number: callsign AVA9373 is flight AV 9373. Certain.
2. route:  some flights use a callsign with letters (AVA94Y). If exactly one unclaimed flight of that
           airline fits the position, direction and time in several rounds, it is taken as probable.
           A plain number that is not in the schedule is left alone: mostly an international flight.
"""
import re
from collections import Counter

from .geo import bearing, distance_km

# ICAO callsign prefixes per IATA code in the GTFS feed
AIRLINES = {
    "9R": ("NSE",),                      # SATENA
    "AV": ("AVA", "AVR", "GLG", "TAI"),  # Avianca, its ATR fleet, Avianca Ecuador, Avianca El Salvador
    "JA": ("JEC", "JAT"),                # JetSMART Colombia, JetSMART
    "LA": ("ARE", "LAN"),                # LATAM Colombia, LATAM
    "P5": ("RPB",),                      # Wingo
    "VE": ("EFY",),                      # Clic
}
PREFIXES = {icao: iata for iata, codes in AIRLINES.items() for icao in codes}
EARLY, LATE = 3600, 8 * 3600             # number match: around the scheduled times
ROUTE_EARLY, ROUTE_LATE = 600, 3600      # route match
VOTES = 3


def parse(callsign):
    """'AVA9373' -> ('AV', 9373); 'AVA94Y' -> ('AV', None); other airlines -> None."""
    airline = PREFIXES.get((callsign or "")[:3])
    if not airline:
        return None
    rest = callsign[3:]
    return airline, int(rest) if re.fullmatch(r"\d+", rest) else None


def _fits(flight, aircraft):
    lat, lon = aircraft["lat"], aircraft["lon"]
    total = distance_km(*flight.from_pos, *flight.to_pos)
    gone, left = distance_km(*flight.from_pos, lat, lon), distance_km(lat, lon, *flight.to_pos)
    if gone + left > total * 1.1 + 40:
        return False
    if aircraft.get("track") is not None and gone > 50 and left > 50:
        off = abs((aircraft["track"] - bearing(lat, lon, *flight.to_pos) + 180) % 360 - 180)
        return off < 50
    return True


class Matcher:
    def __init__(self):
        self._votes = {}    # callsign -> (time of last vote, Counter of flight keys)
        self._claimed = {}  # flight key -> time of last match by number

    def match(self, aircraft, flights, now):
        """Returns {hex: (flight, method)} for a list of aircraft."""
        found, rest = {}, []
        by_number = {}
        for flight in flights:
            by_number.setdefault((flight.airline, flight.number), []).append(flight)
        for plane in aircraft:
            parsed = parse(plane["callsign"])
            if not parsed:
                continue
            options = [f for f in by_number.get(parsed, ())
                       if f.departure - EARLY <= now <= f.arrival + LATE]
            # same number twice a day: the leg that fits the position, then the nearest in time
            options.sort(key=lambda f: (not _fits(f, plane),
                                        max(f.departure - now, now - f.arrival, 0)))
            if options:
                found[plane["hex"]] = (options[0], "number")
                self._claimed[options[0].key] = now
            elif parsed[1] is None and not plane["on_ground"]:
                rest.append((plane, parsed[0]))
        self._claimed = {k: t for k, t in self._claimed.items() if now - t < 24 * 3600}
        self._votes = {k: v for k, v in self._votes.items() if now - v[0] < 3600}
        for plane, airline in rest:
            options = [f for f in flights if f.airline == airline and f.key not in self._claimed
                       and f.departure - ROUTE_EARLY <= now <= f.arrival + ROUTE_LATE and _fits(f, plane)]
            votes = self._votes.get(plane["callsign"], (0, Counter()))[1]
            if len(options) == 1:
                votes[options[0].key] += 1
                self._votes[plane["callsign"]] = (now, votes)
            top = votes.most_common(2)
            if top and top[0][1] >= VOTES and (len(top) == 1 or top[0][1] > 2 * top[1][1]):
                flight = next((f for f in flights if f.key == top[0][0]), None)
                if flight and flight.key not in self._claimed:
                    found[plane["hex"]] = (flight, "route")
        return found
