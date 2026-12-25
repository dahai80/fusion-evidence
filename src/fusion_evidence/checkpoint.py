# Checkpoint-cursor import: replays journal lines after the persisted
# cursor, verifies every line below the cursor against the raw-line hash
# recorded at import time (a line whose bytes changed after import is
# tampering and pauses the import), dedupes exact replays, and records
# same-id/different-content lines as revisions of the same fact — the
# console re-observes a fact with an evolved decision under the same
# event_id, which is new evidence, not corruption. Malformed lines are
# quarantined. The cursor and all progress are persisted atomically.

import json
import logging
import os

from .journal import canonical, content_hash
from .quarantine import Quarantine

logger = logging.getLogger(__name__)

STATE_VERSION = 2


def event_hash(rec):
    # Identity content: what the event says. Chain fields (seq, prev,
    # hash), clock fields (ts, occurred_at) and line encoding are excluded;
    # they change on every legitimate re-observation.
    facts = rec["facts"] if "facts" in rec else rec.get("fact_keys")
    body = {
        "event_id": rec.get("event_id"),
        "kind": rec.get("kind"),
        "source": rec.get("source"),
        "tenant_id": rec.get("tenant_id"),
        "facts": facts,
        "payload": rec.get("payload"),
    }
    return content_hash(canonical(body))


class ImportPaused(Exception):
    # Import must stop and wait for operator resolution.
    pass


def empty_state():
    return {"version": STATE_VERSION, "cursor": 0, "line_hashes": {}, "events": {}}


def load_state(path):
    if not os.path.exists(path):
        return empty_state()
    with open(path, "r", encoding="utf-8") as f:
        state = json.load(f)
    if state.get("version") != STATE_VERSION:
        msg = f"checkpoint version {state.get('version')} != {STATE_VERSION}, re-import required"
        raise ImportPaused(msg)
    return state


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(canonical(state) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    logger.info("checkpoint saved cursor=%s", state.get("cursor"))


class Importer:
    def __init__(self, journal, state_path, quarantine_dir):
        self.journal = journal
        self.state_path = str(state_path)
        self.quarantine = Quarantine(quarantine_dir)

    def _pause(self, cursor, line_hashes, events_ledger, message):
        # Persist progress made so far, then stop for operator resolution.
        state = {
            "version": STATE_VERSION,
            "cursor": cursor,
            "line_hashes": line_hashes,
            "events": events_ledger,
        }
        save_state(self.state_path, state)
        raise ImportPaused(message)

    def run(self):
        state = load_state(self.state_path)
        cursor = state["cursor"]
        line_hashes = state["line_hashes"]
        events_ledger = state["events"]
        events = []
        for i, raw, rec in self.journal.lines():
            raw_hash = content_hash(raw)
            if i <= cursor:
                # Tamper check: an already-imported line must still be
                # byte-identical. Modified, reordered or corrupted history
                # pauses the import for a human.
                if line_hashes.get(str(i)) != raw_hash:
                    msg = f"line {i} below cursor changed after import, diverging evidence"
                    self._pause(cursor, line_hashes, events_ledger, msg)
                continue
            if rec is None:
                # Preserve the raw line, quarantine it, and stop without
                # advancing the cursor past it.
                self.quarantine.quarantine(self.journal.path, i, raw, "malformed JSON")
                msg = f"malformed line {i} quarantined, cursor held at {cursor}"
                self._pause(cursor, line_hashes, events_ledger, msg)
            event_id = rec.get("event_id") or event_hash(rec)
            ehash = event_hash(rec)
            revisions = events_ledger.setdefault(event_id, [])
            if ehash in revisions:
                logger.info(
                    "duplicate event_id=%s at line %s, exact replay is a no-op", event_id, i
                )
            else:
                if revisions:
                    logger.info(
                        "event_id=%s line %s imported as revision %s",
                        event_id,
                        i,
                        len(revisions) + 1,
                    )
                events.append(rec)
                revisions.append(ehash)
            line_hashes[str(i)] = raw_hash
            cursor = i
        final = {
            "version": STATE_VERSION,
            "cursor": cursor,
            "line_hashes": line_hashes,
            "events": events_ledger,
        }
        save_state(self.state_path, final)
        logger.info("import complete: %s new events, cursor=%s", len(events), cursor)
        return events
