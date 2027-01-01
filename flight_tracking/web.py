"""HTTP: map page, JSON, GeoJSON, CSV and Prometheus metrics. Read-only."""
import csv
import io
import json
import logging
import re
import time
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import geo
from .schedule import BOGOTA

log = logging.getLogger("web")
PAGE = (Path(__file__).parent / "page.html").read_bytes()


def metrics(monitor, now):
    lines = []

    def metric(name, help_text, kind, values):
        lines.append(f"# HELP flight_tracking_{name} {help_text}")
        lines.append(f"# TYPE flight_tracking_{name} {kind}")
        for labels, value in values:
            text = ",".join(f'{k}="{v}"' for k, v in labels.items())
            lines.append(f"flight_tracking_{name}{'{' + text + '}' if text else ''} {value}")

    status = monitor.status
    metric("source_up", "1 if the last round of the source succeeded", "gauge",
           [({"source": s}, int(v["ok"])) for s, v in status.items()])
    metric("source_last_success_timestamp_seconds", "Time of the last successful round", "gauge",
           [({"source": s}, v["last_success"]) for s, v in status.items() if v["last_success"]])
    metric("source_rounds_total", "Successful rounds since start", "counter",
           [({"source": s}, v["rounds"]) for s, v in status.items()])
    metric("source_errors_total", "Failed rounds since start", "counter",
           [({"source": s}, v["errors"]) for s, v in status.items()])
    metric("source_aircraft", "Aircraft over Colombia or on a scheduled flight in the last round", "gauge",
           [({"source": s}, v["aircraft"]) for s, v in status.items()])
    planes = monitor.aircraft(now)
    metric("aircraft", "Aircraft right now, all sources together", "gauge",
           [({"scheduled": "yes"}, sum(bool(p["flight"]) for p in planes)),
            ({"scheduled": "no"}, sum(not p["flight"] for p in planes))])
    report = monitor.report(now=now)
    metric("scheduled_flights", "Scheduled domestic flights today", "gauge", [({}, report["scheduled"])])
    for key, text in (("measured", "Completed flights today during which the source worked"),
                      ("seen", "Measured flights today that the source saw")):
        metric(f"flights_{key}", text, "gauge",
               [({"source": s, "airline": a}, v[key])
                for s, r in report["sources"].items() for a, v in sorted(r["airlines"].items())])
    return "\n".join(lines) + "\n"


def geojson(monitor, now):
    planes = monitor.aircraft(now)
    return {"type": "FeatureCollection", "attribution": monitor.attribution(), "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [p["lon"], p["lat"]]},
         "properties": {k: v for k, v in p.items() if k not in ("lat", "lon")}} for p in planes]}


def flights_csv(rows, sources):
    def clock(stamp):
        return datetime.fromtimestamp(stamp, BOGOTA).isoformat(timespec="seconds") if stamp else ""

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    fields = ("measured", "seen", "method", "callsign", "registration", "first", "last", "positions",
              "origin_km", "destination_km")
    writer.writerow(["day", "flight", "trip_id", "origin", "destination", "departure", "arrival"]
                    + [f"{s}_{f}" for s in sources for f in fields])
    for r in rows:
        line = [r["day"], r["flight"], r["trip_id"], r["origin"], r["destination"],
                clock(r["departure"]), clock(r["arrival"])]
        for s in sources:
            cell = r["sources"][s]
            line += [clock(cell.get(f)) if f in ("first", "last")
                     else int(cell[f]) if f in ("measured", "seen") else cell.get(f, "") for f in fields]
        writer.writerow(line)
    return out.getvalue()


def serve(monitor, port):
    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "flight-tracking", ""

        def _send(self, body, kind="application/json", code=200):
            if not isinstance(body, (bytes, str)):
                body = json.dumps(body, ensure_ascii=False)
            body = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url, now = urlsplit(self.path), time.time()
            day = parse_qs(url.query).get("date", [None])[0]
            try:
                if day is not None:
                    if not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
                        raise ValueError
                    date.fromisoformat(day)
            except ValueError:
                return self._send({"error": "date must be YYYY-MM-DD"}, code=400)
            try:
                if url.path == "/":
                    self._send(PAGE, "text/html")
                elif url.path == "/health":
                    alive = monitor.alive()
                    self._send({"alive": alive, "schedule": monitor.schedule is not None,
                                "sources": monitor.status}, code=200 if alive else 503)
                elif url.path == "/metrics":
                    self._send(metrics(monitor, now), "text/plain; version=0.0.4")
                elif url.path == "/aircraft.json":
                    self._send({"time": now, "attribution": monitor.attribution(), "aircraft": monitor.aircraft(now)})
                elif url.path == "/aircraft.geojson":
                    self._send(geojson(monitor, now), "application/geo+json")
                elif url.path == "/outline.json":
                    self._send(geo.OUTLINE)
                elif url.path == "/report.json":
                    self._send(monitor.report(day, now))
                elif url.path == "/flights.json":
                    self._send({"attribution": monitor.attribution(), "flights": monitor.flights(day, now)})
                elif url.path == "/flights.csv":
                    self._send(flights_csv(monitor.flights(day, now), monitor.names), "text/csv")
                else:
                    self._send({"error": "not found"}, code=404)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                log.exception("request %s failed", self.path)
                self._send({"error": "internal error"}, code=500)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("", port), Handler)
