"""Offline tests for the text -> graph step. The Claude API call itself is not exercised here."""

import shutil
from pathlib import Path

import pytest

from travelclaim.engine import assess
from travelclaim.extract import Incomplete, Journey, Leg, to_graph
from travelclaim.store import Store, check

BLANK = dict(departure_airport_icao=None, arrival_airport_icao=None, scheduled_arrival_utc=None,
             delay_minutes=None, cause="Unknown", callsign=None, operated_by_eu_carrier=None,
             missed_because_of_leg=None, lost_value_eur=None)


def journey(**flight_overrides) -> Journey:
    flight = {**BLANK, "kind": "flight", "description": "Paris to Barcelona flight",
              "departure_airport_icao": "LFPG", "arrival_airport_icao": "lebl",
              "scheduled_arrival_utc": "2026-12-10T09:30:00Z", "delay_minutes": 250,
              "cause": "TechnicalFault", **flight_overrides}
    return Journey(booking_type="separate_tickets", missing=[], legs=[
        Leg(**flight),
        Leg(**{**BLANK, "kind": "train", "description": "train to Valencia",
               "missed_because_of_leg": 0, "lost_value_eur": 62}),
        Leg(**{**BLANK, "kind": "cruise", "description": "cruise from Valencia",
               "missed_because_of_leg": 1, "lost_value_eur": 940}),
    ])


def test_extracted_journey_is_valid_and_assessable(tmp_path):
    shutil.copy(Path(__file__).parent / "fixtures/airports.ttl", tmp_path / "airports.ttl")
    claim = to_graph(journey())
    check(claim)
    fixed, loss = assess(claim, Store(tmp_path))["claims"]
    assert fixed["amount_eur"] == 250.0
    assert loss["amount_eur"] == 1002.0


def test_missing_facts_become_questions():
    with pytest.raises(Incomplete) as error:
        to_graph(journey(delay_minutes=None, arrival_airport_icao=None))
    assert error.value.questions == [
        "Paris to Barcelona flight: what was the arrival airport?",
        "Paris to Barcelona flight: what was the delay at arrival?",
    ]


def test_model_reported_gaps_block_the_claim():
    incomplete = journey()
    incomplete.missing.append("Which Paris airport did you leave from?")
    with pytest.raises(Incomplete):
        to_graph(incomplete)
