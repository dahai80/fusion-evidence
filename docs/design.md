# fusion-evidence Design

Design reference for `fusion-evidence` v0.1.1. Usage quick-start lives in the [README](../README.md); this document specifies data formats, semantics and guarantees.

## 1. Purpose

Audit evidence for business actions (G1 decisions, bids, deliveries, receipts): prove that an action happened, that records were not tampered with, and who is accountable. Cross-cutting library + CLI, pure Python standard library, no server, no port.

Consolidates three prior implementations:

| Source | Contribution |
|---|---|
| `fusion-console/internal/server/businesspilot.go` | append-only JSONL journal, fsync per append, derived event identity |
| `fusion-console/scripts/pilot_import.py` | checkpoint-cursor import, quarantine, pause-for-human semantics, exit codes 0/1/2 |
| `factory-ai/internal/evidence/` | content-addressed store, atomic no-overwrite publish, grace-period orphan recovery |

## 2. Hash-Chain Journal

File: JSONL, one JSON object per line, UTF-8, Unicode-safe (`ensure_ascii=false`), fsync after every append.

Line schema (native format):

```json
{
  "seq": 3,
  "event_id": "<sha256>",
  "kind": "g1_decision",
  "source": "console",
  "fact_keys": {"external_id": "...", "bid_id": null, "message_id": null},
  "payload": {"decision": "accept"},
  "ts": "2026-12-25T09:15:52Z",
  "prev": "<hash of previous line, 64 zeros for line 1>",
  "hash": "<sha256 of the canonical JSON of the record without this field>"
}
```

- Canonical form: `json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))`.
- `event_id = sha256(canonical({source, fact_keys}))` over the stable fact keys (`external_id`, `bid_id`, `message_id`): the same fact seen twice keeps one identity; the same external id from a different source stays distinct.
- Appending onto a broken tail (malformed line, seq gap, broken prev link) fails loudly instead of extending a corrupt chain.

## 3. Checkpoint Import

State file (`state.json`, version 2, written atomically: temp file + fsync + `os.replace`):

```json
{
  "version": 2,
  "cursor": 80,
  "line_hashes": {"1": "<sha256 of raw line>", "2": "..."},
  "events": {"<event_id>": ["<content hash>", "..."]}
}
```

Semantics, processed in journal order:

| Case | Behavior |
|---|---|
| Line below cursor, bytes unchanged | skip (already imported) |
| Line below cursor, bytes changed | **pause** (`ImportPaused`): tampering |
| Malformed JSON above cursor | quarantine verbatim + **pause**; cursor never advances past it |
| Exact replay (same event_id + same content hash) | no-op, cursor advances |
| Same event_id, different content | **revision**: imported as additional evidence |
| New event_id | imported |

Pause behavior: progress made so far is persisted *before* pausing; a restarted import re-checks the same conditions deterministically. Exit codes: `0` imported, `1` verification failure, `2` paused.

### Tamper vs revision

Tampering is detected **only below the cursor**: an already-imported line whose bytes changed after import. Above the cursor, the console legitimately re-observes the same external fact with an evolved decision (its `event_id` covers `source + kind + stable fact keys`, not `decision`), so same-id/different-content lines are revisions — new evidence, never a pause. Consumers decide how to merge revisions; the evidence layer only records.

Content hash excludes chain fields (`seq`, `prev`, `hash`), clock fields (`ts`, `occurred_at`) and line encoding; it includes `event_id`, `kind`, `source`, `tenant_id`, `facts`/`fact_keys`, `payload`.

## 4. Quarantine

One JSON file per quarantined line, written with `O_EXCL` + fsync:

```json
{"journal": "<abs path>", "line_no": 41, "reason": "malformed JSON", "raw": "{broken", "ts": "..."}
```

Idempotent per `(journal, line_no, reason)`: a paused-and-restarted import never piles up duplicates. The original journal is never modified.

## 5. Content-Addressed Store

Layout: `<root>/refs.json` plus content files at `<root>/<digest[:2]>/<digest>`.

Publication protocol — no step ever overwrites existing content:

1. Write to exclusive temp file (`O_EXCL`), fsync.
2. `os.link` to the digest path — atomic no-overwrite; `FileExistsError` means a concurrent publisher won, verify and return.
3. Unlink the temp name, fsync the parent directory.
4. Optionally `add_ref(digest)`: record the reference in `refs.json` (atomic write + dir fsync).

Reading verifies the content hash against its address; mismatch raises `EvidenceCorrupt`.

Recovery:
- stale `tmp-*` files (interrupted publishes) removed immediately;
- unreferenced content older than the 24h grace period removed;
- referenced and young orphans survive — a crash between publish and `add_ref` self-heals inside the window.

## 6. UDS JSON-RPC Service

`fusion-evidence serve --config service.json` exposes the library to cross-language consumers (Go daemons, remote operators) over a Unix domain socket — the monorepo IPC convention (JSON-RPC 2.0, newline-delimited framing). No TCP listener, no port-registry entry, 100% offline.

Config (JSON file):

```json
{
  "socket_path": "/home/me/.fusion/run/evidence.sock",
  "token_file": "/home/me/.fusion/run/evidence.token",
  "journal": "data/journal.jsonl",
  "state": "data/state.json",
  "quarantine_dir": "data/quarantine",
  "store_root": "data/store"
}
```

Auth: the token file is auto-generated on first start (32 random bytes hex, mode 0600) and never rotated by the server. Every request carries `"token"` in params; mismatch or absence is rejected with JSON-RPC error `-32001`. Comparison is constant-time.

Methods (params → result):

| Method | Params | Result |
|---|---|---|
| `evidence.append` | `kind`, `source`, `payload?`, `fact_keys?` | `event_id`, `seq`, `hash` |
| `evidence.verify` | — | `ok`, `problems[]` |
| `evidence.import` | `format?` (`fusion`\|`console`) | `imported`, `cursor` |
| `evidence.publish` | `content_b64`, `ref?`, `meta?` | `digest`, `bytes` |
| `evidence.recover` | — | `removed[]` |
| `evidence.status` | — | `cursor`, `ledger_size`, `chain_problems[]` |

Error codes: `-32700` parse, `-32600` invalid request, `-32601` method not found, `-32603` internal, `-32001` unauthorized, `-32002` import paused (`ImportPaused` message verbatim). Requests without `id` are notifications and get no reply. All journal/store mutations serialize on one lock; reads run lock-free. A socket left behind by a crashed run is removed on the next start; SIGTERM skips the cleanup path for the same reason.

## 7. Foreign Journals

`import --format console` consumes a fusion-console pilot journal (`events.jsonl`, Go `PilotEvent` lines: `event_id` / `kind` / `source` / `tenant_id` / `occurred_at` / `facts`) strictly read-only. The console's own 12-byte-hex `event_id` is used as identity; divergence/revision logic is identical to section 3.

## 8. Boundaries

1. Evidence is append-only and never overwritten; eval/bench experiment data is refreshed on rerun. No shared storage or schema with eval/bench.
2. Evidence records facts, never judges — no scores, no verdicts, no acceptance decisions.
3. eval/bench may publish a run manifest as an evidence consumer — one-way, optional, severable.

## 9. Library API

```python
from fusion_evidence.journal import Journal
from fusion_evidence.checkpoint import Importer, ImportPaused, load_state
from fusion_evidence.quarantine import Quarantine
from fusion_evidence.store import Store
from fusion_evidence.adapters import ConsolePilotJournal

j = Journal("data/journal.jsonl")
rec = j.append("g1_decision", "console", {"decision": "accept"}, {"external_id": "E1"})
problems = j.verify()  # [] when the chain is intact

importer = Importer(j, "data/state.json", "data/quarantine")
try:
    events = importer.run()
except ImportPaused as e:
    ...  # operator resolution required

s = Store("data/store")
digest = s.publish(b"bytes")
s.add_ref(digest, meta={"run": "r1"})
s.recover()
```

All modules emit structured English log lines for problem localization.
