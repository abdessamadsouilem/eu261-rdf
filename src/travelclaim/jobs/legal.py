"""Legal sources from the EU Publications Office SPARQL endpoint (CELLAR).

For every CELEX number used by the rule nodes in ontology/rules.ttl, fetch the
CELLAR work IRI and its English title, and link the rule node to it.
"""

import httpx
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import DCTERMS, OWL, RDFS

from ..ns import ONTOLOGY_DIR, TC, USER_AGENT
from ..store import Store, new_graph

ENDPOINT = "https://publications.europa.eu/webapi/rdf/sparql"

QUERY = """
PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT ?celex ?work ?title WHERE {
  VALUES ?celex { %s }
  ?work cdm:resource_legal_id_celex ?id .
  FILTER (STR(?id) = ?celex)
  OPTIONAL {
    ?expression cdm:expression_belongs_to_work ?work ;
                cdm:expression_uses_language <http://publications.europa.eu/resource/authority/language/ENG> ;
                cdm:expression_title ?title .
  }
}
"""


def celex_numbers() -> dict[str, list[URIRef]]:
    rules = Graph().parse(ONTOLOGY_DIR / "rules.ttl")
    numbers: dict[str, list[URIRef]] = {}
    for node, celex in rules.subject_objects(TC.celex):
        numbers.setdefault(str(celex), []).append(node)
    return numbers


def to_rdf(bindings: list[dict], numbers: dict[str, list[URIRef]]):
    g = new_graph()
    for row in bindings:
        work = URIRef(row["work"]["value"])
        g.add((work, TC.celex, Literal(row["celex"]["value"])))
        g.add((work, OWL.sameAs, URIRef(f"http://publications.europa.eu/resource/celex/{row['celex']['value']}")))
        if "title" in row:
            g.add((work, RDFS.label, Literal(row["title"]["value"], lang="en")))
        for node in numbers.get(row["celex"]["value"], []):
            g.add((node, DCTERMS.references, work))
    return g


def run(store: Store | None = None) -> int:
    numbers = celex_numbers()
    values = " ".join(f'"{celex}"' for celex in sorted(numbers))
    response = httpx.post(
        ENDPOINT,
        data={"query": QUERY % values},
        headers={"Accept": "application/sparql-results+json", "User-Agent": USER_AGENT},
        timeout=120,
    )
    response.raise_for_status()
    bindings = response.json()["results"]["bindings"]
    found = {row["celex"]["value"] for row in bindings}
    for missing in sorted(set(numbers) - found):
        print(f"legal: CELEX {missing} not found in CELLAR")
    return (store or Store()).write("legal", to_rdf(bindings, numbers), ENDPOINT)
