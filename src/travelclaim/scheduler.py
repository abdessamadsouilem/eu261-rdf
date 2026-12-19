"""Cron jobs. Each job is fetch -> map to RDF -> SHACL validate -> save one named graph."""

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.blocking import BlockingScheduler

from .jobs import airports, flights, legal, weather
from .store import Store

log = logging.getLogger("travelclaim.cron")

JOBS = {
    "airports": airports.run,
    "legal": legal.run,
    "weather": weather.run,
    "flights": flights.run,
}

# Minutes between runs. Flights: 3 airports every 10 min stays under 500 requests/day.
INTERVALS = {"airports": 7 * 24 * 60, "legal": 24 * 60, "weather": 30, "flights": 10}


def run_job(name: str) -> None:
    try:
        log.info("%s: %s triples stored", name, JOBS[name]())
    except Exception:
        log.exception("%s: failed", name)


def start_in_background() -> BackgroundScheduler:
    """Run the cron jobs inside another process (the web server). Live data is refreshed once right away."""
    from datetime import datetime, timedelta, timezone

    scheduler = BackgroundScheduler(timezone="UTC")
    soon = datetime.now(timezone.utc) + timedelta(seconds=20)
    store = Store()
    for name, minutes in INTERVALS.items():
        first = soon if name in ("weather", "flights") or not store.path(name).exists() else None
        options = {"next_run_time": first} if first else {}
        scheduler.add_job(run_job, "interval", minutes=minutes, args=[name], id=name, max_instances=1, **options)
    scheduler.start()
    return scheduler


def start() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    store = Store()
    for name in JOBS:  # first run, in dependency order (flights needs airports)
        if name in ("weather", "flights") or not store.path(name).exists():
            run_job(name)
    scheduler = BlockingScheduler(timezone="UTC")
    for name, minutes in INTERVALS.items():
        scheduler.add_job(run_job, "interval", minutes=minutes, args=[name], id=name)
    log.info("scheduler running; Ctrl+C to stop")
    scheduler.start()
