# Colombia flight tracking

Follows aircraft over Colombia with public ADS-B data and links them to the scheduled domestic flights in
[gtfs-colombia-flights](https://github.com/ColombiaTransit/gtfs-colombia-flights).

The first goal is a measurement: **how many of our flights does each ADS-B source see?** Receivers are run by
volunteers, so mountains, jungle and sea have gaps. The numbers decide whether positions are good enough for
a journey planner.

## Run

```
docker compose up -d
```

The map page is on port 8090. One round per source, without storing anything:

```
docker compose run --rm flight-tracking once
```

`compose.yaml` expects the data volume of OpenTripPlanner (`otp-colombia-data`) on the same host. To use another
copy of the feed, mount it and set `GTFS_PATH`. The feed is loaded again when the file changes.

Without Docker: `GTFS_PATH=feed.zip DATABASE=flights.db python3 -m flight_tracking` (Python 3.11+, no packages).

## Sources

| Source | Default interval | Terms |
|---|---|---|
| [adsb.lol](https://www.adsb.lol) | 60 s | ODbL 1.0: attribution, share-alike |
| [adsb.fi](https://adsb.fi) | 60 s | personal, non-commercial; attribution with link |
| [OpenSky](https://opensky-network.org) | 12 min | non-commercial; 400 credits a day without an account, one round costs 3 |

Only adsb.lol is on unless `SOURCES` says otherwise; `compose.yaml` turns on all three for the comparison. Check the
terms again before the data is used on a site with advertising.

Each round of adsb.lol and adsb.fi is five requests (circles of 250 NM that cover the country), 1.5–2 s apart. After an error
the source waits 2 minutes, doubling up to an hour, or as long as the server asks.

## Settings

| Variable | Default | |
|---|---|---|
| `SOURCES` | `adsb.lol` | comma-separated: `adsb.lol`, `adsb.fi`, `opensky` |
| `GTFS_PATH` | `/gtfs/vuelos.gtfs.zip` | flights feed |
| `DATABASE` | `/data/flights.db` | SQLite |
| `HTTP_PORT` | `8090` | |
| `KEEP_DAYS` | `60` | older results are deleted |
| `ADSBLOL_SECONDS`, `ADSBFI_SECONDS` | `60` | at least 30 |
| `OPENSKY_SECONDS` | `720` | at least 60; lower only with an account |
| `OPENSKY_CLIENT_ID`, `OPENSKY_CLIENT_SECRET` | | optional OpenSky API client |

## Addresses

| Path | |
|---|---|
| `/` | map, coverage of today and the flights in view |
| `/aircraft.json`, `/aircraft.geojson` | current positions |
| `/report.json?date=2027-01-02` | coverage per source, airline and airport, and callsigns without a match |
| `/flights.csv?date=…`, `/flights.json?date=…` | every scheduled flight with what each source saw |
| `/metrics` | Prometheus |
| `/health` | 503 only if the monitor itself is broken; a failing source is in the answer |

Everything is read-only and has no login. Keep it inside your own network.

## How flights are recognised

- **Certain** (`number`): callsign `AVA9373` is flight `AV 9373`, within an hour before departure and eight hours after arrival.
- **Probable** (`route`): callsigns with letters, such as `AVA94Y`. Exactly one unclaimed flight of that airline must fit the
  position, direction and time, in at least three rounds.
- A plain number that is not in the schedule is left alone; mostly an international flight. It is listed under `unmatched`.

The callsign prefixes per airline are in `flight_tracking/matching.py`.

## How coverage is counted

A flight counts for a source (`measured`) when its scheduled arrival has passed and the source worked during at least half of the flight.
`seen` is at least one position. A cancelled flight, or one that flew without a readable callsign, counts as not seen,
so the share of the schedule is a lower limit. The share of flights *seen by any source* compares the sources with each other.
`seen_near` in the report is a position within 30 km of the airport.

## Privacy

Only scheduled airline flights are stored. Private and military aircraft show on the live map if a source publishes them,
but are never saved. There is no position history.

## Tests

```
python3 -m unittest
```

The tests use no network. Border: Natural Earth (public domain).
