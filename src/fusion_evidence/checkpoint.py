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
    path = str(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(canonical(state) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    logger.info("checkpoint saved cursor=%s", state.get("cursor"))


class ImportResult:
    # What one import run observed. Consumers (e.g. the retiring
    # pilot_import) need revisions and quarantined lines for their
    # reports; the evidence layer only records.

    def __init__(self):
        self.events = []
        self.revisions = []
        self.quarantined = []
        self.cursor = 0

    def to_dict(self):
        return {
            "events": self.events,
            "revisions": self.revisions,
            "quarantined": self.quarantined,
            "cursor": self.cursor,
        }

    def __len__(self):
        return len(self.events)

    def __iter__(self):
        return iter(self.events)

    def __getitem__(self, index):
        return self.events[index]


class Importer:
    def __init__(self, journal, state_path, quarantine_dir, on_malformed="pause"):
        self.journal = journal
        self.state_path = str(state_path)
        self.quarantine = Quarantine(quarantine_dir)
        # pause: stop the whole import at the malformed line (evidence
        # default). skip: quarantine it, hold the cursor there, keep
        # importing the rest — the pilot_import-compatible behavior.
        if on_malformed not in ("pause", "skip"):
            raise ValueError(f"unknown on_malformed policy: {on_malformed}")
        self.on_malformed = on_malformed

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
        result = ImportResult()
        malformed_hold = None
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
                # Preserve the raw line verbatim. pause policy: stop here.
                # skip policy: keep going, but the cursor must never pass a
                # quarantined line — it stays parked just before it, so the
                # next run re-examines the line instead of mistaking it for
                # tampering. Lines after it re-import as no-ops each run.
                self.quarantine.quarantine(self.journal.path, i, raw, "malformed JSON")
                result.quarantined.append({"line_no": i, "raw": raw, "reason": "malformed JSON"})
                if self.on_malformed == "pause":
                    msg = f"malformed line {i} quarantined, cursor held at {cursor}"
                    self._pause(cursor, line_hashes, events_ledger, msg)
                malformed_hold = min(malformed_hold, i) if malformed_hold else i
                continue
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
                    result.revisions.append(
                        {"event_id": event_id, "line_no": i, "revision": len(revisions) + 1}
                    )
                result.events.append(rec)
                revisions.append(ehash)
            line_hashes[str(i)] = raw_hash
            cursor = i
        if malformed_hold:
            # Hold the cursor before the earliest unresolved malformed line
            # even when later lines were imported (skip policy).
            cursor = min(cursor, malformed_hold - 1)
        result.cursor = cursor
        final = {
            "version": STATE_VERSION,
            "cursor": cursor,
            "line_hashes": line_hashes,
            "events": events_ledger,
        }
        save_state(self.state_path, final)
        logger.info(
            "import complete: %s events, %s revisions, %s quarantined, cursor=%s",
            len(result.events),
            len(result.revisions),
            len(result.quarantined),
            cursor,
        )
        return result


def migrate_pilot_state(pilot_state_path, journal, target_state_path, quarantine_dir):
    # One-shot migration from the retired pilot_import checkpoint shape
    # {cursor (next line index), event_hashes, line_hashes} to the
    # fusion-evidence shape. The pilot's content hashes use a different
    # formula, so the events ledger is re-baselined from the journal: every
    # line below the pilot cursor is re-verified (against the pilot's
    # raw-line hash when present, then re-parsed) and event content hashes
    # are recomputed with this module's formula. A raw-hash mismatch is
    # tampering and pauses the migration.
    with open(pilot_state_path, "r", encoding="utf-8") as f:
        pilot = json.load(f)
    next_index = int(pilot.get("cursor", 0))
    pilot_line_hashes = pilot.get("line_hashes") or {}
    line_hashes = {}
    events_ledger = {}
    # Read the journal exactly the way pilot_import did: physical lines,
    # 0-based index counting blank lines (its checkpoint keys are physical
    # line numbers). The lines() iterators are 1-based and skip blanks, so
    # they cannot address a pilot checkpoint.
    path = getattr(journal, "path", None)
    if path is None:
        path = getattr(getattr(journal, "journal", None), "path", None)
    if path is None:
        raise ImportPaused("migrate_pilot_state needs a journal with a readable path")
    ordinal = 0
    with open(path, "r", encoding="utf-8") as f:
        for i, raw in enumerate(f):
            if i >= next_index:
                break
            raw = raw.rstrip("\n")
            if not raw.strip():
                continue
            # Key the migrated ledger by the lines() ordinal (1-based among
            # non-blank lines) so Importer tamper checks address it directly;
            # compare the recorded hash by physical line i (pilot keys).
            ordinal += 1
            raw_hash = content_hash(raw)
            recorded = pilot_line_hashes.get(str(i)) or pilot_line_hashes.get(i)
            if recorded is not None:
                # pilot_import records the hash of json.dumps(line) - the
                # raw line string re-encoded - not of the raw text itself.
                # Compare against the pilot formula; storing raw_hash below
                # keeps the migrated ledger on this module's formula.
                pilot_hash = content_hash(json.dumps(raw, sort_keys=True, ensure_ascii=False))
                if recorded != pilot_hash and recorded != raw_hash:
                    raise ImportPaused(
                        f"line {i} below pilot cursor changed after import, diverging evidence"
                    )
            line_hashes[str(ordinal)] = raw_hash
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                # Historical malformed line: leave it out of the ledger;
                # the regular import will quarantine it again on first run.
                continue
            event_id = rec.get("event_id") or event_hash(rec)
            events_ledger.setdefault(event_id, []).append(event_hash(rec))
    state = {
        "version": STATE_VERSION,
        "cursor": ordinal,
        "line_hashes": line_hashes,
        "events": events_ledger,
    }
    save_state(target_state_path, state)
    logger.info(
        "migrated pilot checkpoint: cursor=%s, %s event identities re-baselined",
        next_index,
        len(events_ledger),
    )
    return state
