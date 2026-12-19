"""File-backed RDF store: one Turtle file per source, loaded as one named graph each."""

from datetime import datetime, timezone
from pathlib import Path

from pyshacl import validate
from rdflib import Dataset, Graph, Literal, URIRef
from rdflib.namespace import XSD

from .ns import GEO, GRAPH, GRAPHS_DIR, ONTOLOGY_DIR, PROV, SOSA, TC

PREFIXES = {"tc": TC, "sosa": SOSA, "geo": GEO, "prov": PROV}


class ValidationError(Exception):
    pass


def new_graph() -> Graph:
    g = Graph()
    for prefix, namespace in PREFIXES.items():
        g.bind(prefix, namespace)
    return g


def check(graph: Graph) -> None:
    """Raise ValidationError if the graph breaks the SHACL shapes."""
    shapes = Graph().parse(ONTOLOGY_DIR / "shapes.ttl")
    conforms, _, report = validate(graph, shacl_graph=shapes)
    if not conforms:
        raise ValidationError(report)


class Store:
    def __init__(self, directory: Path = GRAPHS_DIR):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        return self.directory / f"{name}.ttl"

    def read(self, name: str) -> Graph:
        g = new_graph()
        if self.path(name).exists():
            g.parse(self.path(name))
        return g

    def write(self, name: str, graph: Graph, source_url: str, append: bool = False) -> int:
        """Validate, stamp provenance and save. Returns the number of triples stored."""
        check(graph)
        out = self.read(name) if append else new_graph()
        out += graph
        graph_iri = GRAPH[name]
        out.remove((graph_iri, PROV.generatedAtTime, None))
        out.add((graph_iri, PROV.wasDerivedFrom, URIRef(source_url)))
        out.add((graph_iri, PROV.generatedAtTime,
                 Literal(datetime.now(timezone.utc).replace(microsecond=0), datatype=XSD.dateTime)))
        temporary = self.path(name).with_suffix(".tmp")   # write then swap, so readers never see half a file
        out.serialize(temporary, format="turtle")
        temporary.replace(self.path(name))
        return len(out)

    def dataset(self) -> Dataset:
        """All source graphs plus the ontology and rule nodes, queryable as one union."""
        ds = Dataset(default_union=True)
        for file in sorted(self.directory.glob("*.ttl")):
            ds.graph(GRAPH[file.stem]).parse(file)
        ds.graph(GRAPH["ontology"]).parse(ONTOLOGY_DIR / "travelclaim.ttl")
        ds.graph(GRAPH["rules"]).parse(ONTOLOGY_DIR / "rules.ttl")
        return ds
