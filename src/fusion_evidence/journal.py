# Append-only hash-chain journal: one JSON object per line, fsynced after
# each append. Line hash covers the whole record minus the hash field itself;
# each record links to the previous line hash, so any edit, reorder or
# deletion breaks verification.

import hashlib
import json
import logging
import os
import time

logger = logging.getLogger(__name__)

GENESIS = "0" * 64

# Stable fact keys carried by every event; identity is derived from these
# plus the source so the same fact seen twice keeps one identity while the
# same external id from a different source stays distinct.
FACT_KEYS = ("external_id", "bid_id", "message_id")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def content_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def derive_event_id(source, fact_keys):
    body = {"source": source, "fact_keys": {k: fact_keys.get(k) for k in FACT_KEYS}}
    return content_hash(canonical(body))


class JournalError(Exception):
    pass


class Journal:
    def __init__(self, path):
        self.path = str(path)
        self._last_seq = 0
        self._last_hash = GENESIS
        self._scanned = False

    def _scan(self):
        # Rebuild the tail pointer from disk; fail loudly on a malformed tail
        # instead of appending onto a broken chain.
        seq = 0
        prev = GENESIS
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                for i, raw in enumerate(f, start=1):
                    if not raw.strip():
                        continue
                    try:
                        rec = json.loads(raw)
                    except json.JSONDecodeError as e:
                        raise JournalError(f"malformed journal line {i}: {e}") from e
                    if rec.get("prev") != prev or rec.get("seq") != seq + 1:
                        raise JournalError(f"broken chain at journal line {i}")
                    prev = rec["hash"]
                    seq = rec["seq"]
        self._last_seq = seq
        self._last_hash = prev
        self._scanned = True

    def append(self, kind, source, payload, fact_keys=None):
        if not self._scanned:
            self._scan()
        keys = fact_keys or {}
        event_id = derive_event_id(source, keys)
        record = {
            "seq": self._last_seq + 1,
            "event_id": event_id,
            "kind": kind,
            "source": source,
            "fact_keys": {k: keys.get(k) for k in FACT_KEYS},
            "payload": payload,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "prev": self._last_hash,
        }
        body = canonical(record)
        record["hash"] = content_hash(body)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(canonical(record) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._last_seq = record["seq"]
        self._last_hash = record["hash"]
        logger.info("journal append seq=%s event_id=%s kind=%s", record["seq"], event_id, kind)
        return record

    def lines(self):
        # Yields (line_no, raw_line, record). A malformed line yields
        # record=None instead of raising: verification flags it and the
        # importer quarantines it, keeping the raw bytes available.
        if not os.path.exists(self.path):
            return
        with open(self.path, "r", encoding="utf-8") as f:
            for i, raw in enumerate(f, start=1):
                if not raw.strip():
                    continue
                try:
                    yield i, raw.rstrip("\n"), json.loads(raw)
                except json.JSONDecodeError:
                    yield i, raw.rstrip("\n"), None

    def verify(self):
        # Recheck seq continuity, prev linkage and per-line hash. Returns the
        # list of problems; empty list means the chain is intact.
        problems = []
        seq = 0
        prev = GENESIS
        for i, _, rec in self.lines():
            seq += 1
            if rec is None:
                problems.append(f"line {i}: malformed JSON")
                continue
            if rec.get("seq") != seq:
                problems.append(f"line {i}: seq {rec.get('seq')} != {seq}")
            if rec.get("prev") != prev:
                problems.append(f"line {i}: prev link mismatch")
            body = {k: v for k, v in rec.items() if k != "hash"}
            if rec.get("hash") != content_hash(canonical(body)):
                problems.append(f"line {i}: hash mismatch (tampered or edited)")
            prev = rec.get("hash")
        return problems
