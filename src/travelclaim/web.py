"""Local web app: passenger page at / and admin page at /admin.

Standard library only. Binds to 127.0.0.1 because the admin page has no login:
it can run jobs and query the whole graph.
"""

import base64
import hmac
import json
import os
import socket
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rdflib import Graph
from rdflib.plugins.sparql import prepareQuery
from rdflib.namespace import RDF

from . import kgview, scheduler
from .engine import ClaimError, assess
from .ns import GRAPH, PROV, ROOT, SOSA, TC
from .store import Store, ValidationError

STATIC = Path(__file__).parent / "static"
PAGES = {"/": "index.html", "/admin": "admin.html", "/app.css": "app.css", "/app.js": "app.js", "/kg.js": "kg.js"}
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
MAX_BODY = 1_000_000
MAX_ROWS = 500
ADMIN_PATHS = ("/admin", "/api/status", "/api/kg", "/api/entities", "/api/describe", "/api/sparql", "/api/jobs/")
JOB_COOLDOWN = 600              # seconds between manual runs of one job when admin is open to the network
open_to_network = False
last_manual_run: dict[str, float] = {}
ask_times: deque = deque()      # times of recent Claude calls, for the hourly limit


class CachedStore(Store):
    """Reloads the dataset only when a graph file changes."""

    def __init__(self):
        super().__init__()
        self._dataset, self._stamp = None, None

    def dataset(self):
        stamp = tuple(sorted((f.name, f.stat().st_mtime_ns) for f in self.directory.glob("*.ttl")))
        if stamp != self._stamp:
            self._dataset, self._stamp = super().dataset(), stamp
        return self._dataset


store = CachedStore()
graph_lock = threading.Lock()   # rdflib graphs are not safe for concurrent use
job_lock = threading.Lock()     # one cron job at a time
job_log: dict[str, dict] = {}


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def api_status() -> dict:
    with graph_lock:
        ds = store.dataset()
        graphs = []
        for name in ["airports", "legal", "weather", "flights", "ontology", "rules"]:
            g = ds.graph(GRAPH[name])
            source = g.value(GRAPH[name], PROV.wasDerivedFrom)
            updated = g.value(GRAPH[name], PROV.generatedAtTime)
            graphs.append({
                "name": name,
                "triples": len(g),
                "source": str(source) if source else "local file",
                "updated": str(updated) if updated else None,
                "job": name in scheduler.JOBS,
                "interval_minutes": scheduler.INTERVALS.get(name),
                "last_run": job_log.get(name),
            })
        counts = {
            "airports": len(set(ds.subjects(RDF.type, TC.Airport))),
            "weather_observations": len(set(ds.subjects(RDF.type, SOSA.Observation))),
            "aircraft_sightings": len(set(ds.subjects(RDF.type, TC.Sighting))),
            "rules": len(set(ds.subjects(RDF.type, TC.Rule))),
            "legal_sources": len(set(ds.subjects(RDF.type, TC.LegalSource))),
        }
    key = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    return {"graphs": graphs, "counts": counts, "claude_key": key}


def api_kg() -> dict:
    with graph_lock:
        return kgview.build(store.dataset())


def api_entities() -> dict:
    with graph_lock:
        return kgview.entities(store.dataset())


def api_describe(body: dict) -> dict:
    iris = body.get("iris")
    if not isinstance(iris, list) or not all(isinstance(i, str) for i in iris) or len(iris) > 200:
        raise ApiError("iris must be a list of up to 200 strings.")
    with graph_lock:
        return kgview.describe(store.dataset(), iris)


def api_cases() -> dict:
    return {"cases": [{"name": f.stem, "turtle": f.read_text()}
                      for f in sorted((ROOT / "data" / "cases").glob("*.ttl"))]}


def _reaches_outside(node) -> bool:
    """True if a parsed query uses SERVICE (asks another server) anywhere in its pattern."""
    if getattr(node, "name", None) == "ServiceGraphPattern":
        return True
    children = node.values() if isinstance(node, dict) else node if isinstance(node, (list, tuple)) else ()
    return any(_reaches_outside(child) for child in children)


def api_sparql(body: dict) -> dict:
    query = (body.get("query") or "").strip()
    if not query:
        raise ApiError("Query is empty.")
    try:
        prepared = prepareQuery(query)
    except Exception as error:  # rdflib raises many types for bad queries
        raise ApiError(f"Query failed: {error}")
    # FROM / FROM NAMED make rdflib load the named file or URL on the server; SERVICE calls other servers.
    if prepared.algebra.get("datasetClause") or _reaches_outside(prepared.algebra):
        raise ApiError("FROM, FROM NAMED and SERVICE are turned off. Queries run on the stored graphs only.", 403)
    with graph_lock:
        try:
            result = store.dataset().query(prepared)
            if result.type == "ASK":
                return {"type": "ASK", "answer": bool(result.askAnswer)}
            if result.type in ("CONSTRUCT", "DESCRIBE"):
                return {"type": result.type, "turtle": result.graph.serialize(format="turtle")}
            rows = [["" if v is None else str(v) for v in row] for row in result]
        except Exception as error:  # rdflib raises many types for bad queries
            raise ApiError(f"Query failed: {error}")
    return {"type": "SELECT", "vars": [str(v) for v in result.vars],
            "rows": rows[:MAX_ROWS], "total": len(rows)}


def _assess(claim: Graph) -> dict:
    with graph_lock:
        try:
            return {"verdict": assess(claim, store)}
        except ValidationError as error:
            raise ApiError(f"Claim does not match the SHACL shapes:\n{error}")
        except ClaimError as error:
            raise ApiError(str(error))


def api_assess(body: dict) -> dict:
    try:
        claim = Graph().parse(data=body.get("turtle") or "", format="turtle")
    except Exception as error:
        raise ApiError(f"Turtle could not be parsed: {error}")
    return _assess(claim)


def api_ask(body: dict) -> dict:
    import anthropic

    from .extract import Incomplete, extract, to_graph

    story = (body.get("story") or "").strip()
    if not story:
        raise ApiError("Tell us what happened first.")
    limit, now = int(os.environ.get("ASK_LIMIT_PER_HOUR", "30")), time.time()
    while ask_times and now - ask_times[0] > 3600:
        ask_times.popleft()
    if len(ask_times) >= limit:
        raise ApiError("The hourly limit for plain-text checks is reached. Try the worked example, or come back later.", 429)
    ask_times.append(now)
    try:
        journey = extract(story)
    except TypeError as error:
        if "authentication" not in str(error):
            raise
        raise ApiError("No Claude API key on the server. Set ANTHROPIC_API_KEY and restart.", 503)
    except anthropic.AuthenticationError:
        raise ApiError("The Claude API key was rejected.", 503)
    except anthropic.RateLimitError:
        raise ApiError("Claude API rate limit reached. Try again shortly.", 503)
    except anthropic.APIStatusError as error:
        raise ApiError(f"Claude API error {error.status_code}: {error.message}", 502)
    except anthropic.APIConnectionError:
        raise ApiError("Could not reach the Claude API.", 502)
    except RuntimeError as error:
        raise ApiError(str(error), 502)
    facts = journey.model_dump()
    try:
        claim = to_graph(journey)
    except Incomplete as incomplete:
        return {"questions": incomplete.questions, "facts": facts}
    turtle = claim.serialize(format="turtle")
    return {**_assess(claim), "facts": facts, "turtle": turtle}


def api_job(name: str) -> dict:
    if name not in scheduler.JOBS:
        raise ApiError(f"Unknown job: {name}", 404)
    wait = JOB_COOLDOWN - (time.time() - last_manual_run.get(name, 0))
    if open_to_network and wait > 0:
        raise ApiError(f"This job was run a moment ago. Try again in {int(wait // 60) + 1} min.", 429)
    last_manual_run[name] = time.time()
    if not job_lock.acquire(blocking=False):
        raise ApiError("Another job is running. Wait for it to finish.", 409)
    try:
        from datetime import datetime, timezone
        started = datetime.now(timezone.utc).replace(microsecond=0)
        try:
            entry = {"ok": True, "triples": scheduler.JOBS[name](), "at": started.isoformat()}
        except Exception as error:
            entry = {"ok": False, "error": f"{type(error).__name__}: {error}"[:2000], "at": started.isoformat()}
        job_log[name] = entry
        return entry
    finally:
        job_lock.release()


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: dict, status: int = 200) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def _run(self, handler) -> None:
        try:
            self._json(handler())
        except ApiError as error:
            self._json({"error": str(error)}, error.status)
        except Exception as error:
            self.log_error("unhandled: %r", error)
            self._json({"error": f"Server error ({type(error).__name__}). Details are in the server log."}, 500)

    def _authorized(self) -> bool:
        """Admin page and admin routes need the password when ADMIN_PASSWORD is set (HTTP Basic, any user name)."""
        password = os.environ.get("ADMIN_PASSWORD")
        if not password or not self.path.split("?")[0].startswith(ADMIN_PATHS):
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                supplied = base64.b64decode(header[6:]).decode().partition(":")[2]
            except ValueError:
                supplied = ""
            if hmac.compare_digest(supplied.encode(), password.encode()):
                return True
        body = b"Admin password required."
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Travel Claim admin", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return False

    def do_GET(self) -> None:
        if not self._authorized():
            return
        path = self.path.split("?")[0]
        if path in PAGES:
            file = STATIC / PAGES[path]
            self._send(200, file.read_bytes(), TYPES[file.suffix])
        elif path == "/api/status":
            self._run(api_status)
        elif path == "/api/kg":
            self._run(api_kg)
        elif path == "/api/entities":
            self._run(api_entities)
        elif path == "/api/cases":
            self._run(api_cases)
        else:
            self._json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        if not self._authorized():
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._json({"error": "Request too large."}, 413)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json({"error": "Body must be JSON."}, 400)
        routes = {"/api/ask": api_ask, "/api/assess": api_assess, "/api/sparql": api_sparql, "/api/describe": api_describe}
        if self.path in routes:
            self._run(lambda: routes[self.path](body))
        elif self.path.startswith("/api/jobs/"):
            self._run(lambda: api_job(self.path.rsplit("/", 1)[1]))
        else:
            self._json({"error": "Not found"}, 404)


def lan_address() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 80))   # no packet is sent; this only picks the outgoing interface
            return probe.getsockname()[0]
    except OSError:
        return None


def serve(port: int = 8000, host: str = "127.0.0.1", jobs: bool = False) -> None:
    global open_to_network
    local = host in ("127.0.0.1", "localhost", "::1")
    open_to_network = not local and not os.environ.get("ADMIN_PASSWORD")
    if open_to_network:
        print("Warning: admin page is open to anyone who can reach this server. Set ADMIN_PASSWORD to protect it.")
    server = ThreadingHTTPServer((host, port), Handler)
    shown = "127.0.0.1" if local else (lan_address() or host)
    print(f"Passenger page: http://{shown}:{port}/\nAdmin page:     http://{shown}:{port}/admin")
    print("Admin password: " + ("on (any user name)" if os.environ.get("ADMIN_PASSWORD") else "off, local use only"))
    if jobs:
        import logging
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        scheduler.start_in_background()
        print("Cron jobs: running inside this process")
    print("Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
