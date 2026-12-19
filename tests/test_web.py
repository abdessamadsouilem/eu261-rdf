"""The public SPARQL console must not reach files or other servers."""

import pytest

from travelclaim import web


@pytest.mark.parametrize("query", [
    "SELECT * FROM <file:///proc/self/environ> WHERE { ?s ?p ?o }",
    "SELECT * FROM NAMED <file:///etc/passwd> WHERE { GRAPH ?g { ?s ?p ?o } }",
    "SELECT * WHERE { SERVICE <http://169.254.169.254/> { ?s ?p ?o } }",
    "SELECT * WHERE { ?s ?p ?o OPTIONAL { SERVICE SILENT <http://example.org/sparql> { ?s ?x ?y } } }",
    "ASK FROM <http://example.org/x.ttl> { ?s ?p ?o }",
])
def test_queries_that_reach_outside_are_refused(query):
    with pytest.raises(web.ApiError) as error:
        web.api_sparql({"query": query})
    assert error.value.status == 403


def test_plain_query_still_runs():
    result = web.api_sparql({"query": "PREFIX tc: <https://example.org/travelclaim#> SELECT ?r WHERE { ?r a tc:Rule }"})
    assert result["type"] == "SELECT" and result["total"] == 5


def test_status_reports_only_whether_a_key_exists(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-value-that-must-not-appear")
    assert "sk-ant-test" not in str(web.api_status())
    assert web.api_status()["claude_key"] is True
