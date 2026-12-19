"""The knowledge graph as one diagram: what is stored, how it is linked, where it came from.

Two lanes (legal sources, live data), six columns each:
origin - named graph - records - linked records - named graph - origin.
Every node carries the IRIs it stands for, so the page can show their RDF.
"""

from urllib.parse import urlparse

from rdflib import Dataset, Graph, URIRef
from rdflib.namespace import DCTERMS, OWL, RDF, RDFS, SH, XSD

from .ns import AIRPORT, GEO, GRAPH, ONTOLOGY_DIR, PROV, RULE, SOSA, TC
from .store import new_graph

SOURCE_NAMES = {
    "publications.europa.eu": "EU Publications Office",
    "aviationweather.gov": "NOAA Aviation Weather",
    "api.adsb.lol": "adsb.lol ADS-B network",
    "davidmegginson.github.io": "OurAirports",
}
MAX_BUNDLE = 25
MAX_TRIPLES = 600


def build(ds: Dataset) -> dict:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def node(key, lane, col, kind, domain, label, sub="", iris=(), href=None):
        key = str(key)
        nodes.setdefault(key, {"id": key, "lane": lane, "col": col, "kind": kind, "domain": domain,
                               "label": str(label), "sub": sub, "iris": [str(i) for i in iris], "href": href})
        return key

    def edge(source, target, label):
        edges.append({"from": str(source), "to": str(target), "label": label})

    def graph_pair(name, lane, graph_col, source_col, domain):
        """Named graph node plus the origin it was derived from. Returns the graph node key, or None if empty."""
        g = ds.graph(GRAPH[name])
        if not len(g):
            return None
        key = node(GRAPH[name], lane, graph_col, "graph", domain, f"{name} graph", f"{len(g):,} triples", [GRAPH[name]])
        source = g.value(GRAPH[name], PROV.wasDerivedFrom)
        if source is not None:
            host = urlparse(str(source)).netloc
            origin = node(f"source:{host}", lane, source_col, "source", domain, SOURCE_NAMES.get(host, host), host,
                          [GRAPH[name]], href=str(source))
        else:
            origin = node("source:local", lane, source_col, "source", domain, "Project files", "ontology/rules.ttl", [GRAPH[name]])
        edge(key, origin, "prov:wasDerivedFrom")
        return key

    def eurlex(celex):
        return f"https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:{celex}"

    def records_for(celex):
        return sorted(w for w in ds.subjects(TC.celex, celex) if isinstance(w, URIRef) and "publications.europa.eu" in str(w))

    # --- Legal lane ---------------------------------------------------------
    rules_graph = graph_pair("rules", "legal", 1, 0, "legal")
    legal_graph = graph_pair("legal", "legal", 4, 5, "legal")
    rules = sorted(ds.subjects(RDF.type, TC.Rule), key=str)
    for rule in rules:
        key = node(rule, "legal", 2, "rule", "legal", ds.value(rule, RDFS.label),
                   f"{ds.value(rule, TC.jurisdiction)} · art. {ds.value(rule, TC.article) or 'all'}", [rule],
                   href=eurlex(ds.value(rule, TC.celex)))
        if rules_graph:
            edge(rules_graph, key, "in graph")
    for rule in rules:  # acts first, then cases, both in rule order so links cross less
        celex = ds.value(rule, TC.celex)
        works = records_for(celex)
        title = next((str(ds.value(w, RDFS.label)) for w in works if ds.value(w, RDFS.label)), "")
        act = node(f"celex:{celex}", "legal", 3, "act", "legal", title.split(" of the European")[0].split(" of 2")[0][:60] or f"CELEX {celex}",
                   f"CELEX {celex}", works, href=eurlex(celex))
        edge(rule, act, "dct:references")
        if legal_graph and not any(e["from"] == act and e["to"] == legal_graph for e in edges):
            edge(act, legal_graph, "in graph")
    for rule in rules:
        for case in sorted(ds.objects(rule, TC.interpretedBy), key=str):
            celex = ds.value(case, TC.celex)
            key = node(case, "legal", 3, "case", "legal", ds.value(case, RDFS.label), f"CELEX {celex}",
                       [case, *records_for(celex)], href=eurlex(celex))
            edge(rule, key, "tc:interpretedBy")
            if legal_graph and not any(e["from"] == key and e["to"] == legal_graph for e in edges):
                edge(key, legal_graph, "in graph")

    # --- Live data lane -----------------------------------------------------
    airports_graph = graph_pair("airports", "live", 1, 0, "airports")
    weather_graph = graph_pair("weather", "live", 4, 5, "weather")
    flights_graph = graph_pair("flights", "live", 4, 5, "flights")

    reports: dict = {}
    for obs in ds.subjects(RDF.type, SOSA.Observation):
        reports.setdefault(ds.value(obs, SOSA.hasFeatureOfInterest), []).append(obs)
    aircraft: dict = {}
    for sighting in ds.subjects(RDF.type, TC.Sighting):
        seen_here = aircraft.setdefault(ds.value(sighting, TC.nearAirport), {})
        callsign, seen = str(ds.value(sighting, TC.callsign)), str(ds.value(sighting, TC.seenAt))
        if callsign not in seen_here or seen > seen_here[callsign][0]:
            seen_here[callsign] = (seen, sighting)

    watched = sorted(set(reports) | set(aircraft), key=str)
    for airport in watched:
        icao = ds.value(airport, TC.icao) or str(airport).rsplit("/", 1)[-1]
        key = node(airport, "live", 2, "airport", "airports", icao, str(ds.value(airport, RDFS.label) or "")[:40], [airport])
        if airports_graph:
            edge(airports_graph, key, "in graph")
    for airport in watched:
        icao = ds.value(airport, TC.icao) or str(airport).rsplit("/", 1)[-1]
        if airport in reports and weather_graph:
            latest = sorted(reports[airport], key=lambda o: str(ds.value(o, SOSA.resultTime)), reverse=True)
            severe = sum(1 for o in latest if bool(ds.value(o, TC.severe)))
            key = node(f"{airport}#weather", "live", 3, "weather", "weather", f"{icao} weather reports",
                       f"{len(latest)} METAR · {severe} severe", latest[:MAX_BUNDLE])
            edge(airport, key, "sosa:hasFeatureOfInterest")
            edge(key, weather_graph, "in graph")
        if airport in aircraft and flights_graph:
            latest = [s for _, s in sorted(aircraft[airport].values(), key=lambda item: item[0], reverse=True)]
            ground = sum(1 for s in latest if bool(ds.value(s, TC.onGround)))
            key = node(f"{airport}#aircraft", "live", 3, "aircraft", "flights", f"{icao} aircraft seen",
                       f"{len(latest)} aircraft · {ground} on ground", latest[:MAX_BUNDLE])
            edge(airport, key, "tc:nearAirport")
            edge(key, flights_graph, "in graph")

    kinds = [n["kind"] for n in nodes.values()]
    return {
        "nodes": list(nodes.values()), "edges": edges,
        "lanes": [
            {"id": "legal", "title": "Legal sources",
             "summary": f"{kinds.count('rule')} rules · {kinds.count('act')} legal acts · {kinds.count('case')} court cases"},
            {"id": "live", "title": "Live data",
             "summary": f"{len(watched)} airports watched of {len(set(ds.subjects(RDF.type, TC.Airport))):,} · "
                        f"{sum(len(v) for v in reports.values())} weather reports · {sum(len(v) for v in aircraft.values())} aircraft"},
        ],
    }


def describe(ds: Dataset, iris: list[str]) -> dict:
    """Turtle for the given subjects, plus the named graphs that hold them and where those came from."""
    out: Graph = new_graph()
    out.bind("rule", "https://example.org/rule/")
    out.bind("airport", "https://example.org/airport/")
    out.bind("dct", DCTERMS)
    out.bind("cdm", "http://publications.europa.eu/ontology/cdm#")
    names, total = set(), 0
    for iri in iris:
        subject = URIRef(iri)
        for s, p, o, context in ds.quads((subject, None, None, None)):
            total += 1
            if len(out) < MAX_TRIPLES:
                out.add((s, p, o))
            names.add(str(getattr(context, "identifier", context)).rsplit("/", 1)[-1])
    held_in = []
    for name in sorted(names - {"claim"}):
        g = ds.graph(GRAPH[name])
        source, saved = g.value(GRAPH[name], PROV.wasDerivedFrom), g.value(GRAPH[name], PROV.generatedAtTime)
        held_in.append({"graph": name, "source": str(source) if source else "project file (ontology/)",
                        "saved": str(saved) if saved else None})
    return {"turtle": out.serialize(format="turtle") if len(out) else "", "triples": total,
            "shown": len(out), "subjects": len(iris), "graphs": held_in}


# --- Entity types ------------------------------------------------------------
ENTITY_GROUPS = {
    "Journey": "Claim", "Leg": "Claim", "FlightLeg": "Claim", "TrainLeg": "Claim", "CruiseLeg": "Claim",
    "BookingType": "Claim", "LegStatus": "Claim", "Cause": "Claim", "ExtraordinaryCause": "Claim",
    "Rule": "Law", "LegalSource": "Law",
    "Airport": "Reference and evidence", "Observation": "Reference and evidence", "Sighting": "Reference and evidence",
}
MEANINGS = {  # shown when the ontology has no rdfs:comment for the class
    "Journey": "One passenger's whole trip, made of legs.",
    "Leg": "One part of a journey. Has three kinds: flight, train, cruise.",
    "FlightLeg": "A flight in the journey, with its airports, schedule, delay and stated cause.",
    "TrainLeg": "A train trip in the journey.",
    "CruiseLeg": "A cruise or ferry in the journey.",
    "BookingType": "How the journey was bought: separate tickets or one package.",
    "LegStatus": "What happened to a leg: delayed, cancelled or missed.",
    "Cause": "Reason given for a disruption.",
    "Rule": "A legal rule the engine applies, linked to its article and case law.",
    "LegalSource": "A court case that interprets a rule.",
    "Airport": "An airport, with codes, country and position.",
    "Observation": "One weather report (METAR) for an airport at a point in time.",
}
PREFIXES = [("tc", TC), ("sosa", SOSA), ("geo", GEO), ("prov", PROV), ("rdfs", RDFS), ("dct", DCTERMS),
            ("owl", OWL), ("xsd", XSD), ("rule", RULE), ("airport", AIRPORT), ("rdf", RDF)]
_shapes: Graph | None = None


def curie(iri) -> str:
    text = str(iri)
    for prefix, namespace in PREFIXES:
        if text.startswith(str(namespace)):
            return f"{prefix}:{text[len(str(namespace)):]}"
    return text


def _instance_label(ds: Dataset, instance) -> str:
    for prop in (RDFS.label, TC.icao, TC.callsign, TC.rawMetar):
        value = ds.value(instance, prop)
        if value is not None:
            return str(value)[:44]
    return curie(instance)


def entities(ds: Dataset) -> dict:
    """Entity types of the model: meaning, properties, how many are stored, and a few examples."""
    global _shapes
    if _shapes is None:
        _shapes = Graph().parse(ONTOLOGY_DIR / "shapes.ttl")
    classes = sorted(set(ds.graph(GRAPH["ontology"]).subjects(RDF.type, OWL.Class)), key=str) + [SOSA.Observation]
    groups: dict[str, list] = {"Claim": [], "Law": [], "Reference and evidence": []}
    collected: dict = {}
    for cls in classes:
        name = str(cls).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
        instances = sorted(set(ds.subjects(RDF.type, cls)), key=str)
        properties: dict = {}
        for prop in ds.subjects(RDFS.domain, cls):
            properties[prop] = {"range": ds.value(prop, RDFS.range), "required": False}
        targeting = set(_shapes.subjects(SH.targetClass, cls))
        for shape, prop in _shapes.subject_objects(SH.targetSubjectsOf):  # shape for anything that has this property
            if ds.value(prop, RDFS.domain) == cls:
                targeting.add(shape)
        for shape in targeting:
            for constraint in _shapes.objects(shape, SH.property):
                path = _shapes.value(constraint, SH.path)
                entry = properties.setdefault(path, {"range": None, "required": False})
                entry["range"] = entry["range"] or _shapes.value(constraint, SH.datatype) or ds.value(path, RDFS.range)
                entry["required"] = entry["required"] or int(_shapes.value(constraint, SH.minCount) or 0) > 0
        for instance in instances[:40]:
            for prop in set(ds.predicates(instance, None)) - {RDF.type}:
                properties.setdefault(prop, {"range": ds.value(prop, RDFS.range), "required": False})
        parent = ds.value(cls, RDFS.subClassOf)
        collected[cls] = properties
        groups.setdefault(ENTITY_GROUPS.get(name, "Claim"), []).append({
            "_cls": cls, "_parent": parent,
            "iri": str(cls), "name": name, "curie": curie(cls),
            "meaning": str(ds.value(cls, RDFS.comment) or MEANINGS.get(name, "")),
            "parent": curie(parent) if parent is not None else None,
            "count": len(instances),
            "examples": [{"iri": str(i), "label": _instance_label(ds, i)} for i in instances[:5]],
        })
    for items in groups.values():  # a kind of X also has X's properties
        for item in items:
            cls, parent = item.pop("_cls"), item.pop("_parent")
            merged = {**collected.get(parent, {}), **collected[cls]}
            item["properties"] = [
                {"name": curie(p), "range": curie(v["range"]) if v["range"] is not None else "", "required": v["required"]}
                for p, v in sorted(merged.items(), key=lambda pair: curie(pair[0]))]
    return {"groups": [{"title": title, "entities": items} for title, items in groups.items() if items]}
