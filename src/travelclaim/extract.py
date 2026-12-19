"""Plain text -> claim graph. The only place an LLM is used.

The model turns the passenger's story into structured facts. It does not decide
anything: the facts become RDF, are checked against the SHACL shapes, and the
rule engine does the rest.
"""

from datetime import date
from typing import Literal, Optional

import anthropic
from pydantic import BaseModel
from rdflib import Graph, Literal as RdfLiteral, Namespace
from rdflib.namespace import RDF, RDFS, XSD

from .ns import AIRPORT, TC
from .store import new_graph

MODEL = "claude-opus-5-5"
CLAIM = Namespace("https://example.org/claim/")

Cause = Literal[
    "Weather", "ATCRestriction", "BirdStrike", "ThirdPartyStrike",
    "TechnicalFault", "CrewShortage", "AirlineStaffStrike", "Unknown",
]


class Leg(BaseModel):
    kind: Literal["flight", "train", "cruise"]
    description: str
    departure_airport_icao: Optional[str]
    arrival_airport_icao: Optional[str]
    scheduled_arrival_utc: Optional[str]
    delay_minutes: Optional[int]
    cause: Cause
    callsign: Optional[str]
    operated_by_eu_carrier: Optional[bool]
    missed_because_of_leg: Optional[int]
    lost_value_eur: Optional[float]


class Journey(BaseModel):
    booking_type: Literal["separate_tickets", "package"]
    legs: list[Leg]
    missing: list[str]


SYSTEM = """\
You read a passenger's account of a disrupted journey and record the facts in a fixed structure. \
A separate rule engine uses those facts to work out compensation under EU Regulation 261/2004 and the \
Montreal Convention, so its answer is only as good as the facts you record. Record what the passenger \
said. Where they did not state something, leave the field null and add a short question to `missing`; \
a guessed delay or airport would produce a confident, wrong legal answer.

Legs, in travel order (the list index is the leg number, starting at 0):
- kind: flight, train or cruise. Record other transport (bus, ferry) as train or cruise, whichever is closer.
- description: a few words, e.g. "Paris to Barcelona flight".
- departure_airport_icao / arrival_airport_icao: flights only. Four-letter ICAO codes. You may convert a \
clearly named airport or a city with one main airport; if the city has several airports and the passenger \
did not say which, leave null and ask.
- scheduled_arrival_utc: flights only. ISO 8601 with a Z suffix. Convert from local time at the arrival \
airport. Resolve relative dates ("yesterday") from the date given in the message.
- delay_minutes: flights only. Delay at arrival. If the passenger gives scheduled and actual arrival, compute it.
- cause: the reason the airline or passenger gave for the disruption. Unknown if none was given. Use \
AirlineStaffStrike for strikes by the airline's own staff and ThirdPartyStrike for airport staff, air \
traffic controllers or other outsiders.
- callsign: the ATC callsign only if the passenger gives one. A flight number such as "VY8017" is not a \
callsign; leave null.
- operated_by_eu_carrier: true or false if the airline is named and you know where it is based, else null.
- missed_because_of_leg: for a leg the passenger missed, the index of the leg whose disruption directly \
caused it. A cruise missed because the train was missed points to the train, not the flight.
- lost_value_eur: money lost on a missed leg, in euros. If the passenger gave another currency, leave null \
and ask for the amount in euros.

booking_type: package only if the passenger says the legs were sold together by one organiser or travel \
agent as a package. Otherwise separate_tickets.

missing: questions for the passenger, one per required fact they did not give. Empty if nothing is \
missing. Required facts are: for each flight, both airports, the scheduled arrival and the delay; for \
each missed leg, which leg caused it and the money lost in euros. Everything else is optional, so do \
not ask about the cause, the callsign or the flight number. Ask which airline operated the flight only \
when it departed from outside the EU, Iceland, Norway and Switzerland and landed inside, because only \
then does the airline decide whether EU261 applies."""


class Incomplete(Exception):
    """The story lacks facts the rules need. `questions` lists what to ask the passenger."""

    def __init__(self, questions: list[str]):
        super().__init__("; ".join(questions))
        self.questions = questions


def extract(story: str, today: date | None = None, client: anthropic.Anthropic | None = None) -> Journey:
    client = client or anthropic.Anthropic()
    response = client.messages.parse(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        messages=[{"role": "user", "content": f"Today's date: {today or date.today():%Y-%m-%d}\n\nPassenger's account:\n{story}"}],
        output_format=Journey,
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("The model declined to process this text.")
    if response.stop_reason == "max_tokens" or response.parsed_output is None:
        raise RuntimeError(f"No structured answer from the model (stop_reason={response.stop_reason}).")
    return response.parsed_output


def to_graph(journey: Journey, claim_id: str = "user") -> Graph:
    """Convert extracted facts to a claim graph. Raises Incomplete if required facts are absent."""
    questions = []
    for i, leg in enumerate(journey.legs):
        if leg.kind == "flight":
            for value, what in [
                (leg.departure_airport_icao, "departure airport"),
                (leg.arrival_airport_icao, "arrival airport"),
                (leg.scheduled_arrival_utc, "scheduled arrival time"),
                (leg.delay_minutes, "delay at arrival"),
            ]:
                if value is None:
                    questions.append(f"{leg.description}: what was the {what}?")
        if leg.missed_because_of_leg is not None:
            if leg.lost_value_eur is None:
                questions.append(f"{leg.description}: how much money did you lose, in euros?")
            if not 0 <= leg.missed_because_of_leg < len(journey.legs) or leg.missed_because_of_leg == i:
                questions.append(f"{leg.description}: which earlier leg made you miss it?")
    if not journey.legs:
        questions.append("Which flight was disrupted, and how late did it arrive?")
    if journey.missing or questions:
        # The model's own questions are worded for the passenger; ours are the safety net.
        raise Incomplete(list(dict.fromkeys(journey.missing or questions)))

    ns = Namespace(f"{CLAIM}{claim_id}/")
    g = new_graph()
    g.add((ns.journey, RDF.type, TC.Journey))
    g.add((ns.journey, TC.bookingType, TC.Package if journey.booking_type == "package" else TC.SeparateTickets))
    kinds = {"flight": TC.FlightLeg, "train": TC.TrainLeg, "cruise": TC.CruiseLeg}
    for i, leg in enumerate(journey.legs):
        node = ns[f"leg{i}"]
        g.add((ns.journey, TC.hasLeg, node))
        g.add((node, RDF.type, kinds[leg.kind]))
        g.add((node, RDFS.label, RdfLiteral(leg.description)))
        if leg.kind == "flight":
            g.add((node, TC.departureAirport, AIRPORT[leg.departure_airport_icao.upper()]))
            g.add((node, TC.arrivalAirport, AIRPORT[leg.arrival_airport_icao.upper()]))
            g.add((node, TC.scheduledArrival, RdfLiteral(leg.scheduled_arrival_utc, datatype=XSD.dateTime)))
            g.add((node, TC.delayMinutes, RdfLiteral(leg.delay_minutes)))
            g.add((node, TC.claimedCause, TC[leg.cause]))
            if leg.callsign:
                g.add((node, TC.callsign, RdfLiteral(leg.callsign.strip().upper())))
            if leg.operated_by_eu_carrier is not None:
                g.add((node, TC.operatedByEUCarrier, RdfLiteral(leg.operated_by_eu_carrier)))
        if leg.missed_because_of_leg is not None:
            g.add((node, TC.status, TC.Missed))
            g.add((node, TC.missedBecauseOf, ns[f"leg{leg.missed_because_of_leg}"]))
            g.add((node, TC.lostValue, RdfLiteral(f"{leg.lost_value_eur:.2f}", datatype=XSD.decimal)))
    return g
