"""Aircraft near watched airports from adsb.lol (ODbL 1.0) -> tc:Sighting.

The keyless API allows 500 requests per day per IP. Three airports every ten
minutes is 432 requests per day.
"""

from datetime import datetime, timezone

import httpx
from rdflib import Literal
from rdflib.namespace import RDF, XSD

from ..ns import AIRPORT, GEO, SIGHTING, TC, USER_AGENT, WATCHED_AIRPORTS
from ..store import Store, new_graph

URL = "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius_nm}"
RADIUS_NM = 15


def to_rdf(payload: dict, icao: str):
    g = new_graph()
    now_ms = payload.get("now")
    when = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc) if now_ms else datetime.now(timezone.utc)
    when = when.replace(microsecond=0)
    for aircraft in payload.get("ac") or []:
        callsign = (aircraft.get("flight") or "").strip()
        altitude = aircraft.get("alt_baro")
        if not callsign or altitude is None:
            continue
        node = SIGHTING[f"{icao}-{aircraft.get('hex', 'x')}-{when:%Y%m%dT%H%M%SZ}"]
        g.add((node, RDF.type, TC.Sighting))
        g.add((node, TC.callsign, Literal(callsign)))
        g.add((node, TC.hex, Literal(aircraft.get("hex", ""))))
        g.add((node, TC.nearAirport, AIRPORT[icao]))
        g.add((node, TC.seenAt, Literal(when, datatype=XSD.dateTime)))
        g.add((node, TC.onGround, Literal(altitude == "ground")))
    return g


def run(store: Store | None = None, airports: list[str] = WATCHED_AIRPORTS) -> int:
    store = store or Store()
    known = store.read("airports")
    total = 0
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60) as client:
        for icao in airports:
            lat, lon = known.value(AIRPORT[icao], GEO.lat), known.value(AIRPORT[icao], GEO.long)
            if lat is None or lon is None:
                raise RuntimeError(f"{icao} not in the airports graph. Run the airports job first.")
            url = URL.format(lat=lat, lon=lon, radius_nm=RADIUS_NM)
            response = client.get(url)
            response.raise_for_status()
            total = store.write("flights", to_rdf(response.json(), icao), "https://api.adsb.lol/", append=True)
    return total
