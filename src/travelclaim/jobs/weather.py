"""METAR reports from the NOAA Aviation Weather Center -> sosa:Observation."""

import re
from datetime import datetime, timezone

import httpx
from rdflib import Literal
from rdflib.namespace import RDF, XSD

from ..ns import AIRPORT, OBS, PROV, SOSA, TC, USER_AGENT, WATCHED_AIRPORTS
from ..store import Store, new_graph

URL = "https://aviationweather.gov/api/data/metar"

# Heuristic for "weather bad enough to disrupt flights". A prototype threshold,
# not a legal test: thunderstorm, freezing precipitation, heavy snow, strong gusts
# or very low visibility.
SEVERE_WX = re.compile(r"TS|FZ|\+SN|\+RA|GR|SS|DS|FC|VA")
GUST_LIMIT_KT = 40
VISIBILITY_LIMIT_SM = 0.5


def _number(value):
    try:
        return float(str(value).rstrip("+"))
    except (TypeError, ValueError):
        return None


def is_severe(wx: str, gust, visibility) -> bool:
    return bool(
        (wx and SEVERE_WX.search(wx))
        or (gust is not None and gust >= GUST_LIMIT_KT)
        or (visibility is not None and visibility < VISIBILITY_LIMIT_SM)
    )


def to_rdf(reports: list[dict], source_url: str = URL):
    g = new_graph()
    for report in reports:
        icao, epoch = report.get("icaoId"), report.get("obsTime")
        if not icao or not epoch or not report.get("rawOb"):
            continue
        when = datetime.fromtimestamp(int(epoch), tz=timezone.utc)
        wx = report.get("wxString") or ""
        wind, gust, visibility = _number(report.get("wspd")), _number(report.get("wgst")), _number(report.get("visib"))
        node = OBS[f"{icao}-{when:%Y%m%dT%H%MZ}"]
        g.add((node, RDF.type, SOSA.Observation))
        g.add((node, SOSA.hasFeatureOfInterest, AIRPORT[icao]))
        g.add((node, SOSA.resultTime, Literal(when, datatype=XSD.dateTime)))
        g.add((node, TC.rawMetar, Literal(report["rawOb"])))
        g.add((node, TC.severe, Literal(is_severe(wx, gust, visibility))))
        g.add((node, PROV.wasDerivedFrom, Literal(source_url, datatype=XSD.anyURI)))
        if wx:
            g.add((node, TC.wx, Literal(wx)))
        if wind is not None:
            g.add((node, TC.windKt, Literal(int(wind))))
        if gust is not None:
            g.add((node, TC.gustKt, Literal(int(gust))))
        if visibility is not None:
            g.add((node, TC.visibilitySM, Literal(str(visibility), datatype=XSD.decimal)))
    return g


def run(store: Store | None = None, airports: list[str] = WATCHED_AIRPORTS, hours: int = 3) -> int:
    response = httpx.get(
        URL,
        params={"ids": ",".join(airports), "format": "json", "hours": hours},
        headers={"User-Agent": USER_AGENT},
        timeout=60,
    )
    response.raise_for_status()
    reports = response.json() if response.content else []
    return (store or Store()).write("weather", to_rdf(reports), URL, append=True)
