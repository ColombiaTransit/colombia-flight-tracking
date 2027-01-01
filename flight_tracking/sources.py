"""ADS-B sources. Every source returns the same aircraft records."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "colombia-flight-tracking (+https://github.com/ColombiaTransit/colombia-flight-tracking)"
# Five circles of 250 NM that together cover Colombia, San Andrés and Providencia (checked in the tests).
CIRCLES = ((4.0, -76.5), (9.0, -73.0), (-1.5, -72.5), (3.5, -69.5), (11.0, -79.0))
RADIUS_NM = 250
MAX_AGE = 60  # ignore positions older than this (seconds)


class SourceError(Exception):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


def fetch(url, data=None, headers=None):
    request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        wait = error.headers.get("X-Rate-Limit-Retry-After-Seconds") or error.headers.get("Retry-After") or ""
        raise SourceError(f"HTTP {error.code}", int(wait) if wait.isdigit() else None) from None
    except (OSError, ValueError) as error:  # timeout, DNS, broken JSON
        raise SourceError(f"{type(error).__name__}: {error}") from None


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def from_readsb(row, now):
    """adsb.lol and adsb.fi: readsb fields, altitude in feet, speed in knots."""
    lat, lon, age = _number(row.get("lat")), _number(row.get("lon")), _number(row.get("seen_pos")) or 0
    if lat is None or lon is None or not row.get("hex") or age > MAX_AGE:
        return None
    ground = row.get("alt_baro") == "ground"
    return {
        "hex": row["hex"].lower(), "callsign": (row.get("flight") or "").strip().upper(),
        "registration": row.get("r"), "type": row.get("t"), "lat": lat, "lon": lon,
        "altitude_ft": 0 if ground else _number(row.get("alt_baro")), "on_ground": ground,
        "speed_kt": _number(row.get("gs")), "track": _number(row.get("track")),
        "time": now - age}


def from_opensky(row, now):
    """OpenSky state vector: altitude in metres, speed in m/s."""
    lon, lat, seen = row[5], row[6], row[3]
    if lat is None or lon is None or not seen or now - seen > MAX_AGE:
        return None
    return {
        "hex": row[0].lower(), "callsign": (row[1] or "").strip().upper(),
        "registration": None, "type": None, "lat": lat, "lon": lon,
        "altitude_ft": 0 if row[8] else row[7] and round(row[7] / 0.3048), "on_ground": bool(row[8]),
        "speed_kt": row[9] and round(row[9] / 0.514444, 1), "track": row[10], "time": seen}


class Circles:
    """adsb.lol or adsb.fi: several circles per round, at least `pause` seconds apart."""

    def __init__(self, name, url, interval, pause):
        self.name, self.url, self.interval, self.pause = name, url, interval, pause

    def poll(self):
        planes = {}
        for i, (lat, lon) in enumerate(CIRCLES):
            if i:
                time.sleep(self.pause)
            answer = fetch(self.url.format(lat=lat, lon=lon, radius=RADIUS_NM))
            rows = answer.get("ac") if "ac" in answer else answer.get("aircraft")
            if not isinstance(rows, list):
                raise SourceError("unexpected answer: no aircraft list")
            now = time.time()
            for plane in filter(None, (from_readsb(r, now) for r in rows)):
                if plane["hex"] not in planes or plane["time"] > planes[plane["hex"]]["time"]:
                    planes[plane["hex"]] = plane
        return list(planes.values())


class OpenSky:
    name = "opensky"
    URL = "https://opensky-network.org/api/states/all"
    TOKEN = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
    # A box of at most 400 square degrees costs 3 credits; without an account there are 400 a day.
    BOX = {"lamin": -4.5, "lomin": -82.0, "lamax": 14.0, "lomax": -66.5}

    def __init__(self, interval, client_id="", client_secret=""):
        self.interval, self._id, self._secret = interval, client_id, client_secret
        self._token, self._until = None, 0

    def _headers(self):
        if not (self._id and self._secret):
            return {}
        if time.time() > self._until:
            answer = fetch(self.TOKEN, urllib.parse.urlencode({
                "grant_type": "client_credentials", "client_id": self._id,
                "client_secret": self._secret}).encode())
            self._token = answer["access_token"]
            self._until = time.time() + answer.get("expires_in", 1800) - 60
        return {"Authorization": f"Bearer {self._token}"}

    def poll(self):
        answer = fetch(f"{self.URL}?{urllib.parse.urlencode(self.BOX)}", headers=self._headers())
        now = answer.get("time") or time.time()
        return [p for p in (from_opensky(r, now) for r in answer.get("states") or []) if p]


ATTRIBUTION = {
    "adsb.lol": ("adsb.lol contributors, ODbL 1.0", "https://www.adsb.lol"),
    "adsb.fi": ("adsb.fi", "https://adsb.fi"),
    "opensky": ("The OpenSky Network", "https://opensky-network.org"),
}


def build(env):
    """Sources from the environment: SOURCES=adsb.lol,adsb.fi,opensky"""
    makers = {
        "adsb.lol": lambda: Circles("adsb.lol", "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius}",
                                    max(30, int(env.get("ADSBLOL_SECONDS", 60))), 1.5),
        "adsb.fi": lambda: Circles("adsb.fi", "https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{radius}",
                                   max(30, int(env.get("ADSBFI_SECONDS", 60))), 2),
        "opensky": lambda: OpenSky(max(60, int(env.get("OPENSKY_SECONDS", 720))),
                                   env.get("OPENSKY_CLIENT_ID", ""), env.get("OPENSKY_CLIENT_SECRET", "")),
    }
    names = [n.strip() for n in env.get("SOURCES", "adsb.lol").split(",") if n.strip()]
    unknown = set(names) - set(makers)
    if unknown or not names:
        raise SystemExit(f"SOURCES: unknown or empty {sorted(unknown)}; choose from {', '.join(makers)}")
    return [makers[n]() for n in dict.fromkeys(names)]
