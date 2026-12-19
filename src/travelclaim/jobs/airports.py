"""Airports from OurAirports (public domain) -> tc:Airport."""

import csv
import io

import httpx
from rdflib import Literal
from rdflib.namespace import RDF, RDFS, XSD

from ..ns import AIRPORT, GEO, TC, USER_AGENT
from ..store import Store, new_graph

URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"
KEEP_TYPES = {"large_airport", "medium_airport"}


def to_rdf(csv_text: str):
    g = new_graph()
    for row in csv.DictReader(io.StringIO(csv_text)):
        icao = (row.get("icao_code") or row.get("gps_code") or "").strip().upper()
        if row["type"] not in KEEP_TYPES or len(icao) != 4 or not row["iso_country"]:
            continue
        node = AIRPORT[icao]
        g.add((node, RDF.type, TC.Airport))
        g.add((node, TC.icao, Literal(icao)))
        g.add((node, RDFS.label, Literal(row["name"])))
        g.add((node, TC.country, Literal(row["iso_country"])))
        g.add((node, GEO.lat, Literal(row["latitude_deg"], datatype=XSD.decimal)))
        g.add((node, GEO.long, Literal(row["longitude_deg"], datatype=XSD.decimal)))
        if row.get("iata_code"):
            g.add((node, TC.iata, Literal(row["iata_code"])))
    return g


def run(store: Store | None = None) -> int:
    response = httpx.get(URL, headers={"User-Agent": USER_AGENT}, timeout=300, follow_redirects=True)
    response.raise_for_status()
    return (store or Store()).write("airports", to_rdf(response.text), URL)
