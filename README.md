# travelclaim

Prototype for a legal-semantics class project: an RDF dataset and rule engine that
answers "my flight was late, what am I owed?", including losses on later legs
(missed train, missed cruise).

Not legal advice. Rule summaries and thresholds are prototype wording.

## Run

```sh
uv sync
uv run pytest                                              # offline tests
uv run python -m travelclaim job all                       # run every cron job once
uv run python -m travelclaim schedule                      # run cron jobs on intervals
uv run python -m travelclaim assess data/cases/missed-cruise.ttl

# plain text in, verdict out (needs ANTHROPIC_API_KEY)
uv run python -m travelclaim ask --show-turtle "My flight from Paris CDG to Barcelona on 10 December 2026 \
was due at 10:30 local and landed 4 hours 10 late, technical problem. Separate tickets: I missed my \
62 euro train to Valencia and then my 940 euro cruise."
```

Web app (standard library server, local only):

```sh
uv run python -m travelclaim serve          # http://127.0.0.1:8000/ and /admin
```

- `/` passenger page: plain-text story in, verdict out. "Show a worked example" works without an API key.
- `/admin` four tabs: Graph (one diagram of legal sources and live data, from origin through named graphs
  to linked records; select a box to read its RDF and provenance in a side panel), Entities (entity types of
  the model with their properties, stored counts and examples), Sources and jobs,
  Claim tester, SPARQL.
- `ANTHROPIC_API_KEY` is read from `.env` in the project root if it is not set in the shell.
- Open `/#demo` to load the worked example directly.

The admin page has no login unless `ADMIN_PASSWORD` is set (HTTP Basic, any user name). When it is open on a
network address, each job can be run by hand at most once every 10 minutes.

`ask` sends the text to Claude (`src/travelclaim/extract.py`), which only fills a
fixed structure of facts. Missing facts come back as questions, not guesses.

## How it works

Each cron job does `fetch -> map to RDF -> SHACL validate -> save`, one named
graph per source, stored as Turtle in `data/graphs/`.

| Job | Source | Licence | Interval |
|---|---|---|---|
| `airports` | OurAirports CSV | public domain | weekly |
| `legal` | EU Publications Office SPARQL (CELLAR) | EU reuse policy, attribution | daily |
| `weather` | NOAA Aviation Weather Center METAR | US government data | 30 min |
| `flights` | adsb.lol live API | ODbL 1.0 | 10 min |

`assess` validates a claim graph, derives distance and EU261 scope, runs the
SPARQL rules in `rules/`, checks the carrier's stated cause against weather and
ADS-B data, and prints a verdict with the rule, case law and evidence used.

## Layout

- `ontology/travelclaim.ttl` vocabulary: journey, legs, causes, evidence, rules
- `ontology/rules.ttl` hand-written rule nodes with CELEX numbers and case law links
- `ontology/shapes.ttl` SHACL shapes applied to every job output and every claim
- `rules/*.rq` SPARQL rules (Art. 7 bands, missed-leg chain)
- `src/travelclaim/jobs/` one module per cron job
- `src/travelclaim/engine.py` rule engine
- `data/cases/` example claims

## Known limits

- Delay comes from the passenger. ADS-B confirms it only if the claim gives the
  flight's callsign and the airport is watched (`WATCHED_AIRPORTS` in `ns.py`).
  Open data has no scheduled times and no flight-number-to-callsign mapping.
- "Severe weather" is a heuristic over the METAR (`jobs/weather.py`).
- Only weather is checked against data. Other extraordinary causes are accepted as stated.
- Train and cruise legs are taken from the claim; no rail or sea data source yet.
- The Claude call in `ask` has not been run against the live API yet; only the
  facts-to-graph conversion is tested.
