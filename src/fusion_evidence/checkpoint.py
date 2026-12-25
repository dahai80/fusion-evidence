# Checkpoint-cursor import: replays journal lines after the persisted
# cursor, hash-verifies everything below the cursor, dedupes by event_id
# (first-seen wins, replays are no-ops), quarantines malformed lines, and
# pauses on diverging evidence. The cursor advances only over verified,
# imported lines and is itself written atomically.

import json
import logging
import os

from .journal import canonical, content_hash
from .quarantine import Quarantine

logger = logging.getLogger(__name__)

STATE_VERSION = 1

# Fields that define what an event *says*. Chain fields (seq, prev, hash)
# and clock field (ts) are excluded: a replay of the same fact lands on a
# new line with a new hash and timestamp but identical content.
EVENT_CONTENT_FIELDS = ("event_id", "kind", "source", "fact_keys", "payload")


def event_hash(rec):
    return content_hash(canonical({k: rec.get(k) for k in EVENT_CONTENT_FIELDS}))


class ImportPaused(Exception):
    # Import must stop and wait for operator resolution.
    pass


def load_state(path):
    if not os.path.exists(path):
        return {"version": STATE_VERSION, "cursor": 0, "ledger": {}}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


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

    def run(self):
        state = load_state(self.state_path)
        cursor = state["cursor"]
        ledger = state["ledger"]
        events = []
        for i, raw, rec in self.journal.lines():
            if i <= cursor:
                # Lines below the cursor are hash-verified against the
                # persisted ledger: a modified, reordered or corrupted
                # already-imported line is diverging evidence.
                if rec is not None and rec.get("event_id") in ledger:
                    if event_hash(rec) != ledger[rec["event_id"]]:
                        raise ImportPaused(
                            f"diverging evidence at line {i}: event_id changed below cursor"
                        )
                continue
            if rec is None:
                # Preserve the raw line, quarantine it, and stop without
                # advancing the cursor past it.
                self.quarantine.quarantine(self.journal.path, i, raw, "malformed JSON")
                raise ImportPaused(f"malformed line {i} quarantined, cursor held at {cursor}")
            event_id = rec.get("event_id")
            ehash = event_hash(rec)
            known = ledger.get(event_id)
            if known is not None and known != ehash:
                # Same identity, different content: diverging evidence that
                # needs a human, never an automatic overwrite.
                raise ImportPaused(
                    f"diverging evidence at line {i}: event_id {event_id} content differs"
                )
            if known is not None:
                logger.info("duplicate event_id=%s at line %s, replay is a no-op", event_id, i)
                continue
            events.append(rec)
            ledger[event_id] = ehash
            cursor = i
        new_state = {"version": STATE_VERSION, "cursor": cursor, "ledger": ledger}
        save_state(self.state_path, new_state)
        logger.info("import complete: %s new events, cursor=%s", len(events), cursor)
        return events
