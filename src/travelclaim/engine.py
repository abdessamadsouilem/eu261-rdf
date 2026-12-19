"""Rule engine: derive facts for a claim, run the SPARQL rules, check evidence, build a verdict.

No LLM here. Every amount in the verdict comes from a query over the graph and
points to a rule node and the data that supports it.
"""

from datetime import timedelta
from math import asin, cos, radians, sin, sqrt

from rdflib import Dataset, Graph, Literal
from rdflib.namespace import DCTERMS, RDF, RDFS, XSD

from .ns import EU261_COUNTRIES, GEO, GRAPH, RULE, RULES_DIR, TC
from .store import Store, check

MONTREAL_DELAY_CAP_SDR = 6303
WEATHER_WINDOW_BEFORE = timedelta(hours=12)

WEATHER_QUERY = """
PREFIX tc: <https://example.org/travelclaim#>
PREFIX sosa: <http://www.w3.org/ns/sosa/>
SELECT ?time ?raw ?severe WHERE {
  ?obs a sosa:Observation ; sosa:hasFeatureOfInterest ?airport ;
       sosa:resultTime ?time ; tc:rawMetar ?raw ; tc:severe ?severe .
  FILTER (?airport IN (?dep, ?arr))
  FILTER (?time >= ?from && ?time <= ?to)
} ORDER BY ?time
"""

LANDING_QUERY = """
PREFIX tc: <https://example.org/travelclaim#>
SELECT (MIN(?time) AS ?landed) WHERE {
  ?s a tc:Sighting ; tc:callsign ?callsign ; tc:nearAirport ?arr ;
     tc:onGround true ; tc:seenAt ?time .
  FILTER (?time >= ?from && ?time <= ?to)
}
"""


class ClaimError(Exception):
    pass


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1, lon1, lat2, lon2 = map(radians, (lat1, lon1, lat2, lon2))
    a = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * asin(sqrt(a))


def enrich(ds: Dataset, claim: Graph) -> None:
    """Add distance, intra-EU flag and EU261 scope to each flight leg of the claim."""
    for leg in set(claim.subjects(RDF.type, TC.FlightLeg)):
        ends = []
        for prop in (TC.departureAirport, TC.arrivalAirport):
            airport = claim.value(leg, prop)
            lat, lon, country = (ds.value(airport, p) for p in (GEO.lat, GEO.long, TC.country))
            if lat is None or lon is None or country is None:
                raise ClaimError(f"Airport {airport} is not in the airports graph.")
            ends.append((float(lat), float(lon), str(country)))
        (lat1, lon1, c1), (lat2, lon2, c2) = ends
        departs_eu, arrives_eu = c1 in EU261_COUNTRIES, c2 in EU261_COUNTRIES
        eu_carrier = bool(claim.value(leg, TC.operatedByEUCarrier, default=Literal(False)))
        distance = round(haversine_km(lat1, lon1, lat2, lon2), 1)
        claim.set((leg, TC.distanceKm, Literal(str(distance), datatype=XSD.decimal)))
        claim.set((leg, TC.intraEU, Literal(departs_eu and arrives_eu)))
        claim.set((leg, TC.inScopeEU261, Literal(departs_eu or (arrives_eu and eu_carrier))))


def _rule(ds: Dataset, name: str) -> dict:
    node = RULE[name]
    source = ds.value(node, DCTERMS.source)
    return {
        "rule": str(ds.value(node, RDFS.label)),
        "rule_iri": str(node),
        "source": str(source) if source else None,
        "cases": sorted(str(ds.value(c, RDFS.label)) for c in ds.objects(node, TC.interpretedBy)),
    }


def _weather(ds: Dataset, leg) -> tuple[int, list[str]]:
    """Return (observations in window, raw METARs flagged severe) for both airports of a leg."""
    scheduled = ds.value(leg, TC.scheduledArrival).toPython()
    delay = int(ds.value(leg, TC.delayMinutes))
    rows = list(ds.query(WEATHER_QUERY, initBindings={
        "dep": ds.value(leg, TC.departureAirport),
        "arr": ds.value(leg, TC.arrivalAirport),
        "from": Literal(scheduled - WEATHER_WINDOW_BEFORE, datatype=XSD.dateTime),
        "to": Literal(scheduled + timedelta(minutes=delay), datatype=XSD.dateTime),
    }))
    return len(rows), [str(r.raw) for r in rows if bool(r.severe)]


def _observed_delay(ds: Dataset, leg) -> int | None:
    """Minutes between scheduled arrival and first ADS-B ground sighting, if the callsign was seen."""
    callsign = ds.value(leg, TC.callsign)
    if callsign is None:
        return None
    scheduled = ds.value(leg, TC.scheduledArrival).toPython()
    rows = list(ds.query(LANDING_QUERY, initBindings={
        "callsign": callsign,
        "arr": ds.value(leg, TC.arrivalAirport),
        "from": Literal(scheduled - timedelta(hours=1), datatype=XSD.dateTime),
        "to": Literal(scheduled + timedelta(hours=24), datatype=XSD.dateTime),
    }))
    if not rows or rows[0].landed is None:
        return None
    return round((rows[0].landed.toPython() - scheduled).total_seconds() / 60)


def _fixed_compensation(ds: Dataset) -> tuple[list[dict], set]:
    """EU261 Art. 7 claims. Also returns the legs where the carrier's defence is supported."""
    claims, exempt_legs = [], set()
    for row in ds.query((RULES_DIR / "art7.rq").read_text()):
        cause = ds.value(row.cause, RDFS.label) if row.cause else None
        claim = {
            **_rule(ds, "eu261-art7"),
            "purpose": "For the delay itself",
            "leg": str(row.leg),
            "against": "airline",
            "amount_eur": float(row.amount),
            "status": "due",
            "reasons": [f"Arrived {int(row.delay)} min late (3 h or more); distance {float(row.distance):.0f} km."],
            "evidence": [],
        }
        observed = _observed_delay(ds, row.leg)
        if observed is None:
            claim["evidence"].append("Delay taken from the passenger's statement; no ADS-B sighting to confirm it.")
        else:
            claim["evidence"].append(f"ADS-B: first ground sighting {observed} min after scheduled arrival.")

        if bool(row.extraordinary):
            defence = _rule(ds, "eu261-art5-3")
            if row.cause == TC.Weather:
                total, severe = _weather(ds, row.leg)
                if severe:
                    claim["status"], claim["amount_eur"] = "not due", 0.0
                    claim["reasons"].append(f"Carrier cites {cause}; severe weather is on record ({defence['rule']}).")
                    claim["evidence"] += severe
                    exempt_legs.add(row.leg)
                elif total:
                    claim["reasons"].append(
                        f"Carrier cites {cause}, but none of the {total} METAR reports at either airport shows severe weather.")
                else:
                    claim["status"] = "due unless carrier proves its defence"
                    claim["reasons"].append(
                        f"Carrier cites {cause}; the dataset has no weather reports for that time, so this is unchecked.")
            else:
                claim["status"], claim["amount_eur"] = "not due", 0.0
                claim["reasons"].append(
                    f"Carrier cites {cause} ({defence['rule']}). Accepted as stated; the dataset cannot check this cause.")
                exempt_legs.add(row.leg)
        elif cause:
            claim["reasons"].append(f"Stated cause, {cause}, is not an extraordinary circumstance.")
        claims.append(claim)
    return claims, exempt_legs


def _consequential_loss(ds: Dataset, exempt_legs: set, fixed_total: float) -> list[dict]:
    claims = []
    for row in ds.query((RULES_DIR / "cascade.rq").read_text()):
        loss = float(row.loss)
        if row.booking == TC.Package:
            claims.append({
                **_rule(ds, "ptd-organiser"), "purpose": "For what you lost afterwards",
                "leg": str(row.root), "against": "package organiser",
                "amount_eur": loss, "status": "claim from organiser",
                "reasons": [f"{int(row.legs)} later leg(s) missed, all part of one package."], "evidence": [],
            })
            continue
        claim = {
            **_rule(ds, "montreal-art19"), "purpose": "For what you lost afterwards",
            "leg": str(row.root), "against": "airline",
            "amount_eur": loss, "status": "claim with proof of loss",
            "reasons": [
                f"{int(row.legs)} later leg(s) missed because of this flight; total loss EUR {loss:.2f}.",
                f"Capped at {MONTREAL_DELAY_CAP_SDR} SDR per passenger.",
            ],
            "evidence": [],
        }
        if row.root in exempt_legs:
            claim["status"] = "unlikely to succeed"
            claim["reasons"].append("The carrier's extraordinary-circumstances defence is supported, and a similar defence exists here.")
        elif fixed_total:
            claim["reasons"].append(
                f"The EUR {fixed_total:.0f} fixed compensation may be deducted ({_rule(ds, 'eu261-art12')['rule']}).")
        claims.append(claim)
    return claims


def _total(claims: list[dict]) -> dict:
    """Range the passenger can claim overall. The fixed sum may be deducted from loss repaid by the same airline."""
    live = [c for c in claims if c["amount_eur"] > 0 and not c["status"].startswith(("not due", "unlikely"))]
    fixed = sum(c["amount_eur"] for c in live if c["purpose"] == "For the delay itself")
    airline_loss = sum(c["amount_eur"] for c in live if c["purpose"] != "For the delay itself" and c["against"] == "airline")
    other_loss = sum(c["amount_eur"] for c in live if c["purpose"] != "For the delay itself" and c["against"] != "airline")
    highest = fixed + airline_loss + other_loss
    lowest = max(fixed, airline_loss) + other_loss if fixed and airline_loss else highest
    return {"min_eur": lowest, "max_eur": highest, "deduction_possible": lowest != highest}


def assess(claim: Graph, store: Store | None = None) -> dict:
    """Validate a claim graph and return the verdict."""
    check(claim)
    ds = (store or Store()).dataset()
    enrich(ds, claim)
    target = ds.graph(GRAPH["claim"])
    for triple in claim:
        target.add(triple)

    try:
        fixed, exempt_legs = _fixed_compensation(ds)
        fixed_total = sum(c["amount_eur"] for c in fixed)
        claims = fixed + _consequential_loss(ds, exempt_legs, fixed_total)
    finally:
        ds.remove_graph(target)  # the dataset may be a shared, cached one
    return {"claims": claims, "total": _total(claims), "disclaimer": "Prototype output. Not legal advice."}
