"""Distances, bearings and the outline of Colombia."""
import json
from math import asin, atan2, cos, degrees, hypot, radians, sin, sqrt
from pathlib import Path

OUTLINE = json.loads((Path(__file__).parent / "colombia.json").read_text())
_RING = [tuple(p) for p in OUTLINE["mainland"]]
_SEGMENTS = list(zip(_RING, _RING[1:] + _RING[:1]))
_ISLANDS = [tuple(p) for p in OUTLINE["islands"]]
ISLAND_KM = 50
BORDER_KM = 20  # airports such as Cartagena and Leticia lie right on the coast or border


def distance_km(lat1, lon1, lat2, lon2):
    a = (sin(radians(lat2 - lat1) / 2) ** 2
         + cos(radians(lat1)) * cos(radians(lat2)) * sin(radians(lon2 - lon1) / 2) ** 2)
    return 12742 * asin(min(1, sqrt(a)))


def bearing(lat1, lon1, lat2, lon2):
    dlon = radians(lon2 - lon1)
    a, b = radians(lat1), radians(lat2)
    return degrees(atan2(sin(dlon) * cos(b), cos(a) * sin(b) - sin(a) * cos(b) * cos(dlon))) % 360


def _to_segment_km(lat, lon, a, b):
    """Distance to a short border segment, on a flat map around the point."""
    scale = 111.2 * cos(radians(lat))
    ax, ay = (a[0] - lon) * scale, (a[1] - lat) * 111.2
    dx, dy = (b[0] - a[0]) * scale, (b[1] - a[1]) * 111.2
    t = max(0, min(1, -(ax * dx + ay * dy) / ((dx * dx + dy * dy) or 1)))
    return hypot(ax + t * dx, ay + t * dy)


def in_colombia(lat, lon):
    """Mainland including a margin along coast and border, or near San Andrés or Providencia."""
    if not (-5 < lat < 15 and -83 < lon < -66):
        return False
    inside = False
    for (x1, y1), (x2, y2) in _SEGMENTS:
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return (inside or any(distance_km(lat, lon, y, x) < ISLAND_KM for x, y in _ISLANDS)
            or any(_to_segment_km(lat, lon, a, b) < BORDER_KM for a, b in _SEGMENTS))
