import argparse
import json
import logging
import os
import sys

from rdflib import Graph

from . import scheduler
from .engine import assess


def print_verdict(verdict: dict) -> None:
    total = verdict["total"]
    if total["max_eur"]:
        amount = (f"between EUR {total['min_eur']:.2f} and EUR {total['max_eur']:.2f}" if total["deduction_possible"]
                  else f"EUR {total['max_eur']:.2f}")
        print(f"\nYou can claim {amount} in total, from {len(verdict['claims'])} separate claim(s).")
        if total["deduction_possible"]:
            print("The lower figure applies if the fixed sum is deducted from the repayment of your losses (EU261 Art. 12).")
    for claim in verdict["claims"]:
        print(f"\n{claim['purpose']}: {claim['rule']}")
        print(f"  against: {claim['against']}   amount: EUR {claim['amount_eur']:.2f}   status: {claim['status']}")
        for reason in claim["reasons"]:
            print(f"  - {reason}")
        for item in claim["evidence"]:
            print(f"  evidence: {item}")
        if claim["cases"]:
            print(f"  case law: {'; '.join(claim['cases'])}")
        if claim["source"]:
            print(f"  source: {claim['source']}")
    if not verdict["claims"]:
        print("No rule in the dataset gives a claim for this journey.")
    print(f"\n{verdict['disclaimer']}")


def run_ask(args) -> None:
    import anthropic

    from .engine import ClaimError
    from .extract import Incomplete, extract, to_graph

    story = args.story or sys.stdin.read()
    try:
        claim = to_graph(extract(story))
    except Incomplete as incomplete:
        print("More information needed:")
        for question in incomplete.questions:
            print(f"  - {question}")
        sys.exit(2)
    except TypeError as error:  # the SDK raises this when it finds no credentials at all
        if "authentication" not in str(error):
            raise
        sys.exit("No Claude API credentials found. Set ANTHROPIC_API_KEY.")
    except anthropic.AuthenticationError:
        sys.exit("Claude API key missing or invalid. Set ANTHROPIC_API_KEY.")
    except anthropic.RateLimitError:
        sys.exit("Claude API rate limit reached. Try again shortly.")
    except anthropic.APIStatusError as error:
        sys.exit(f"Claude API error {error.status_code}: {error.message}")
    except anthropic.APIConnectionError:
        sys.exit("Could not reach the Claude API.")
    if args.show_turtle:
        print(claim.serialize(format="turtle"))
    try:
        verdict = assess(claim)
    except ClaimError as error:
        sys.exit(str(error))
    if args.json:
        print(json.dumps(verdict, indent=2))
    else:
        print_verdict(verdict)


def load_env_file() -> None:
    """Read KEY=value lines from the project's .env. Variables already set in the shell win."""
    import os

    from .ns import ROOT

    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def main() -> None:
    load_env_file()
    parser = argparse.ArgumentParser(prog="travelclaim")
    sub = parser.add_subparsers(dest="command", required=True)
    job = sub.add_parser("job", help="run one cron job now")
    job.add_argument("name", choices=[*scheduler.JOBS, "all"])
    sub.add_parser("schedule", help="run all cron jobs on their intervals")
    assess_cmd = sub.add_parser("assess", help="assess a claim written as Turtle")
    assess_cmd.add_argument("claim")
    assess_cmd.add_argument("--json", action="store_true")
    ask = sub.add_parser("ask", help="assess a journey described in plain text (uses the Claude API)")
    ask.add_argument("story", nargs="?", help="the passenger's account; read from stdin if omitted")
    ask.add_argument("--show-turtle", action="store_true", help="print the extracted claim graph")
    ask.add_argument("--json", action="store_true")
    serve_cmd = sub.add_parser("serve", help="start the local web app (passenger page and admin page)")
    serve_cmd.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")),
                           help="defaults to the PORT environment variable, else 8000")
    serve_cmd.add_argument("--jobs", action="store_true", help="also run the cron jobs inside this process")
    serve_cmd.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to share on your network (needs ADMIN_PASSWORD)")
    args = parser.parse_args()

    if args.command == "serve":
        from .web import serve
        serve(args.port, args.host, args.jobs)
        return
    if args.command == "ask":
        run_ask(args)
        return

    if args.command == "schedule":
        scheduler.start()
    elif args.command == "job":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        for name in scheduler.JOBS if args.name == "all" else [args.name]:
            scheduler.run_job(name)
    else:
        verdict = assess(Graph().parse(args.claim))
        if args.json:
            print(json.dumps(verdict, indent=2))
        else:
            print_verdict(verdict)


if __name__ == "__main__":
    main()
