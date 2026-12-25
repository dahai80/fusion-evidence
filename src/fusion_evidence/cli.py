# CLI entry point. Exit codes mirror pilot_import.py: 0 success, 1
# verification/mismatch failure, 2 import paused (checkpoint or conflict).

import argparse
import json
import logging
import sys

from . import __version__
from .adapters import ConsolePilotJournal
from .checkpoint import ImportPaused, Importer, load_state
from .journal import Journal
from .server import serve
from .store import EvidenceCorrupt, Store, StoreError

logger = logging.getLogger("fusion_evidence")


def _setup_logging(verbose):
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def cmd_serve(args):
    with open(args.config, "r", encoding="utf-8") as f:
        config = json.load(f)
    serve(config)
    return 0


def cmd_append(args):
    journal = Journal(args.journal)
    payload = (
        json.loads(sys.stdin.read())
        if args.payload_file is None
        else json.load(open(args.payload_file))
    )
    fact_keys = json.loads(args.fact_keys) if args.fact_keys else {}
    rec = journal.append(args.kind, args.source, payload, fact_keys)
    print(json.dumps({"seq": rec["seq"], "event_id": rec["event_id"], "hash": rec["hash"]}))
    return 0


def cmd_verify(args):
    problems = Journal(args.journal).verify()
    if problems:
        for p in problems:
            print(p, file=sys.stderr)
        return 1
    print("journal chain intact")
    return 0


def cmd_import(args):
    source = Journal(args.journal) if args.format == "fusion" else ConsolePilotJournal(args.journal)
    importer = Importer(source, args.state, args.quarantine_dir, on_malformed=args.on_malformed)
    try:
        result = importer.run()
    except ImportPaused as e:
        logger.error("import paused: %s", e)
        print(f"import paused: {e}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "imported": len(result.events),
                "revisions": result.revisions,
                "quarantined": result.quarantined,
                "cursor": result.cursor,
            }
        )
    )
    return 0


def cmd_publish(args):
    store = Store(args.root)
    data = sys.stdin.buffer.read() if args.file is None else open(args.file, "rb").read()
    digest = store.publish(data)
    if args.ref:
        store.add_ref(digest, meta=json.loads(args.meta) if args.meta else None)
    print(digest)
    return 0


def cmd_recover(args):
    store = Store(args.root)
    report = store.recover()
    print(json.dumps(report.to_dict()))
    return 0


def cmd_status(args):
    state = load_state(args.state)
    problems = Journal(args.journal).verify()
    print(
        json.dumps(
            {
                "cursor": state["cursor"],
                "ledger_size": len(state["events"]),
                "chain_problems": problems,
            }
        )
    )
    return 0 if not problems else 1


def build_parser():
    parser = argparse.ArgumentParser(
        prog="fusion-evidence", description="append-only audit evidence toolkit"
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("append", help="append one event read from stdin (JSON)")
    p.add_argument("--journal", required=True)
    p.add_argument("--kind", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--fact-keys", help="JSON object with stable fact keys")
    p.add_argument("--payload-file", help="read payload from file instead of stdin")
    p.set_defaults(func=cmd_append)

    p = sub.add_parser("verify", help="verify journal hash chain")
    p.add_argument("--journal", required=True)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("serve", help="run the UDS JSON-RPC service (config: JSON file)")
    p.add_argument(
        "--config",
        required=True,
        help="service config JSON: socket_path, token_file, "
        "journal, state, quarantine_dir, store_root",
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("import", help="import journal events past the checkpoint cursor")
    p.add_argument("--journal", required=True)
    p.add_argument("--state", required=True)
    p.add_argument("--quarantine-dir", required=True)
    p.add_argument(
        "--format",
        choices=["fusion", "console"],
        default="fusion",
        help="journal format: native fusion-evidence or fusion-console pilot journal",
    )
    p.add_argument(
        "--on-malformed",
        choices=["pause", "skip"],
        default="pause",
        help="pause: stop at the malformed line; skip: quarantine it, hold the cursor, keep going",
    )
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("publish", help="publish bytes from stdin into the content-addressed store")
    p.add_argument("--root", required=True)
    p.add_argument("--file", help="read from file instead of stdin")
    p.add_argument(
        "--ref", action="store_true", help="record a reference so recovery keeps this object"
    )
    p.add_argument("--meta", help="JSON metadata stored with the reference")
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("recover", help="remove orphans and stale temp files")
    p.add_argument("--root", required=True)
    p.set_defaults(func=cmd_recover)

    p = sub.add_parser("status", help="show checkpoint cursor and journal chain health")
    p.add_argument("--journal", required=True)
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_status)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    try:
        return args.func(args)
    except (StoreError, EvidenceCorrupt) as e:
        logger.error("%s", e)
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
