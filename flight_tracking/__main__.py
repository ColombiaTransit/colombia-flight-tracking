"""python -m flight_tracking [serve|once|health]"""
import logging
import os
import signal
import sys
import threading
import time
import urllib.request

from .monitor import Monitor
from .sources import SourceError, build
from .web import serve


def once(monitor):
    """One round per source, to see whether everything works. Writes to memory only."""
    failed = False
    for source in monitor.sources:
        try:
            planes = monitor.handle(source, source.poll(), time.time())
        except SourceError as error:
            print(f"{source.name}: FAILED, {error}")
            failed = True
            continue
        flights = [p for p in planes if p["flight"]]
        print(f"{source.name}: {len(planes)} aircraft, {len(flights)} on a scheduled flight")
        for p in flights:
            f = p["flight"]
            print(f"  {p['callsign']:<9}{f.name:<9}{f.origin}-{f.destination}  {p['altitude_ft'] or 0:>6} ft  {p['method']}")
    return int(failed)


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "serve"
    env, port = os.environ, int(os.environ.get("HTTP_PORT", 8090))
    if command == "health":
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as answer:
            return int(answer.status != 200)
    if command not in ("serve", "once"):
        print(__doc__)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    database = ":memory:" if command == "once" else env.get("DATABASE", "/data/flights.db")
    monitor = Monitor(build(env), env.get("GTFS_PATH", "/gtfs/vuelos.gtfs.zip"), database,
                      int(env.get("KEEP_DAYS", 60)))
    if command == "once":
        return once(monitor)
    stop = threading.Event()
    server = serve(monitor, port)

    def quit_(*_):
        stop.set()
        threading.Thread(target=server.shutdown).start()

    signal.signal(signal.SIGTERM, quit_)
    signal.signal(signal.SIGINT, quit_)
    monitor.start(stop)
    logging.info("sources: %s; listening on port %d", ", ".join(monitor.names), port)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
