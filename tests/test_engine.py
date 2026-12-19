import shutil
from pathlib import Path

import pytest
from rdflib import Graph

from travelclaim.engine import assess
from travelclaim.jobs import flights, weather
from travelclaim.ns import ROOT
from travelclaim.store import Store, ValidationError

FIXTURES = Path(__file__).parent / "fixtures"

PREFIXES = """
@prefix tc: <https://example.org/travelclaim#> .
@prefix airport: <https://example.org/airport/> .
@prefix ex: <https://example.org/claim/test/> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
"""

# 2026-12-12T09:20Z, thunderstorm with 48 kt gusts at Frankfurt
STORM = {"icaoId": "EDDF", "obsTime": 1797067200, "wxString": "+TSRA", "wspd": 28, "wgst": 48, "visib": 2,
         "rawOb": "METAR EDDF 120920Z 24028G48KT 3000 +TSRA BKN012CB 06/05 Q0992"}
CALM = {**STORM, "wxString": "", "wgst": None, "visib": "6+",
        "rawOb": "METAR EDDF 120920Z 24008KT 9999 FEW030 06/02 Q1015"}


@pytest.fixture
def store(tmp_path):
    shutil.copy(FIXTURES / "airports.ttl", tmp_path / "airports.ttl")
    return Store(tmp_path)


def flight(dep: str, arr: str, delay: int, cause: str = "TechnicalFault", extra: str = "") -> Graph:
    return Graph().parse(format="turtle", data=PREFIXES + f"""
        ex:journey a tc:Journey ; tc:bookingType tc:SeparateTickets ; tc:hasLeg ex:flight .
        ex:flight a tc:FlightLeg ;
            tc:departureAirport airport:{dep} ; tc:arrivalAirport airport:{arr} ;
            tc:scheduledArrival "2026-12-12T18:00:00Z"^^xsd:dateTime ;
            tc:delayMinutes {delay} ; tc:claimedCause tc:{cause} {extra} .
    """)


def test_missed_train_and_cruise(store):
    verdict = assess(Graph().parse(ROOT / "data/cases/missed-cruise.ttl"), store)
    fixed, loss = verdict["claims"]
    assert (fixed["amount_eur"], fixed["status"]) == (250.0, "due")
    assert loss["rule"].startswith("Montreal Convention")
    assert loss["amount_eur"] == 1002.0
    assert loss["against"] == "airline"
    assert any("may be deducted" in r for r in loss["reasons"])
    assert (fixed["purpose"], loss["purpose"]) == ("For the delay itself", "For what you lost afterwards")
    assert verdict["total"] == {"min_eur": 1002.0, "max_eur": 1252.0, "deduction_possible": True}


def test_package_booking_goes_to_organiser(store):
    claim = Graph().parse(ROOT / "data/cases/missed-cruise.ttl")
    text = claim.serialize(format="turtle").replace("tc:SeparateTickets", "tc:Package")
    verdict = assess(Graph().parse(data=text, format="turtle"), store)
    assert verdict["claims"][1]["against"] == "package organiser"
    assert verdict["total"] == {"min_eur": 1252.0, "max_eur": 1252.0, "deduction_possible": False}


@pytest.mark.parametrize("dep, arr, amount", [
    ("LFPG", "LEBL", 250.0),   # about 860 km
    ("EDDF", "GCTS", 400.0),   # over 1,500 km, inside the EU
    ("EDDF", "KJFK", 600.0),   # over 3,500 km
])
def test_distance_bands(store, dep, arr, amount):
    assert assess(flight(dep, arr, 200), store)["claims"][0]["amount_eur"] == amount


def test_under_three_hours_gives_nothing(store):
    assert assess(flight("LFPG", "LEBL", 179), store)["claims"] == []


def test_flight_into_eu_needs_eu_carrier(store):
    assert assess(flight("KJFK", "EDDF", 300), store)["claims"] == []
    with_carrier = flight("KJFK", "EDDF", 300, extra="; tc:operatedByEUCarrier true")
    assert assess(with_carrier, store)["claims"][0]["amount_eur"] == 600.0


def test_weather_defence_supported_by_metar(store):
    store.write("weather", weather.to_rdf([STORM]), weather.URL)
    verdict = assess(flight("EDDF", "KJFK", 300, "Weather"), store)
    claim = verdict["claims"][0]
    assert (claim["status"], claim["amount_eur"]) == ("not due", 0.0)
    assert any("+TSRA" in e for e in claim["evidence"])
    assert verdict["total"]["max_eur"] == 0


def test_weather_defence_contradicted_by_metar(store):
    store.write("weather", weather.to_rdf([CALM]), weather.URL)
    claim = assess(flight("EDDF", "KJFK", 300, "Weather"), store)["claims"][0]
    assert (claim["status"], claim["amount_eur"]) == ("due", 600.0)


def test_weather_defence_without_data_is_flagged(store):
    claim = assess(flight("EDDF", "KJFK", 300, "Weather"), store)["claims"][0]
    assert claim["status"] == "due unless carrier proves its defence"


def test_adsb_sighting_confirms_delay(store):
    payload = {"now": 1797109200000,  # 2026-12-12T21:00Z, three hours after schedule
               "ac": [{"hex": "3c6444", "flight": "DLH400  ", "alt_baro": "ground"}]}
    store.write("flights", flights.to_rdf(payload, "KJFK"), "https://api.adsb.lol/")
    claim = assess(flight("EDDF", "KJFK", 180, extra='; tc:callsign "DLH400"'), store)["claims"][0]
    assert "ADS-B: first ground sighting 180 min after scheduled arrival." in claim["evidence"]


def test_invalid_claim_is_rejected(store):
    bad = Graph().parse(format="turtle", data=PREFIXES + """
        ex:journey a tc:Journey ; tc:bookingType tc:SeparateTickets ; tc:hasLeg ex:flight .
        ex:flight a tc:FlightLeg ; tc:departureAirport airport:LFPG .
    """)
    with pytest.raises(ValidationError):
        assess(bad, store)
