from pathlib import Path

from rdflib import Namespace

TC = Namespace("https://example.org/travelclaim#")
AIRPORT = Namespace("https://example.org/airport/")
RULE = Namespace("https://example.org/rule/")
GRAPH = Namespace("https://example.org/graph/")
OBS = Namespace("https://example.org/observation/")
SIGHTING = Namespace("https://example.org/sighting/")
SOSA = Namespace("http://www.w3.org/ns/sosa/")
GEO = Namespace("http://www.w3.org/2003/01/geo/wgs84_pos#")
PROV = Namespace("http://www.w3.org/ns/prov#")

ROOT = Path(__file__).resolve().parents[2]
ONTOLOGY_DIR = ROOT / "ontology"
RULES_DIR = ROOT / "rules"
GRAPHS_DIR = ROOT / "data" / "graphs"

USER_AGENT = "travelclaim-prototype/0.1"

# Airports the flight and weather jobs watch (ICAO codes).
WATCHED_AIRPORTS = ["LFPG", "LEBL", "EDDF"]

# States where EU261 applies to departing flights: EU27 plus Iceland, Norway, Switzerland.
# Simplification: outermost regions and overseas territories are not handled.
EU261_COUNTRIES = frozenset(
    "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE "
    "IS NO CH".split()
)
