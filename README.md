# fusion-evidence

English | [简体中文](README_CN.md)

Cross-cutting audit-evidence capability for the Fusion monorepo: append-only, tamper-evident hash-chain journal, checkpoint-cursor import, quarantine, and content-addressed publish/recover.

Answers one question: *did this business action happen, was it tampered with, who is accountable?*

## Status

v0.1.2 — all four capabilities implemented and verified against the real fusion-console pilot journal (80 lines: 40 events incl. 20 revisions, replay-clean, zero quarantined), a UDS JSON-RPC service surface for cross-language consumers, structured import reporting with revision/quarantine observability, and the tenant-scoped blob-store contract with legal holds and typed recovery. 63 tests passing, ruff clean, CI on push/PR. Stdlib-only.

## Install

```bash
cd /Users/dahai/fusion && source .venv/bin/activate
cd fusion-evidence && pip install -e ".[test]"
pytest tests/
```

## CLI Usage

```bash
# Append one event (payload via stdin, fsynced, hash-chained)
echo '{"decision": "accept"}' | fusion-evidence append \
  --journal data/journal.jsonl --kind g1_decision --source console \
  --fact-keys '{"external_id": "E1"}'

# Verify the hash chain (exit 1 on tamper)
fusion-evidence verify --journal data/journal.jsonl

# Import past the checkpoint cursor (exit 2 when paused for a human;
# malformed lines are quarantined, cursor never advances past them)
fusion-evidence import --journal data/journal.jsonl \
  --state data/state.json --quarantine-dir data/quarantine

# Same, for a fusion-console pilot journal (events.jsonl, read-only):
fusion-evidence import --journal ~/.fusion/fusion-console/business-team/pilot/default/events.jsonl \
  --state data/state.json --quarantine-dir data/quarantine --format console

# Publish bytes into the content-addressed store and record a reference
cat evidence.bin | fusion-evidence publish --root data/store --ref --meta '{"run": "r1"}'

# Remove orphans past the 24h grace period and stale temp files
fusion-evidence recover --root data/store

# Cursor + chain health
fusion-evidence status --journal data/journal.jsonl --state data/state.json

# Run the UDS JSON-RPC service for cross-language consumers (Go daemons):
# newline-delimited JSON-RPC 2.0, shared-secret auth in a 0600 token file.
# See docs/design.md §6 for the config schema and method table.
# Optional HTTP plane: add "http_port": 11523 to service.json and the daemon
# also serves POST http://127.0.0.1:11523/v1/evidence/append (loopback bind
# hard-coded; same shared secret as `Authorization: Bearer <token>`; reply
# adds `chain_hash` alongside `hash` for the cowork factory node contract,
# fusion-cowork#916).
fusion-evidence serve --config service.json
```

## Design

Full format specifications, import semantics and library API: [docs/design.md](docs/design.md). Architecture, hard boundaries with `fusion-eval` / `fusion-bench`, and core invariants: see [CLAUDE.md](CLAUDE.md). Changes: [CHANGELOG.md](CHANGELOG.md).

Layout: `src/fusion_evidence/` — `journal.py` (append-only hash chain), `checkpoint.py` (cursor import, diverging-evidence pause), `quarantine.py` (preserved malformed lines), `store.py` (content-addressed publish/recover), `cli.py`. Tests in `tests/`.

## Scope

- **Hash-chain journal** — append-only JSONL, fsync per append, derived event IDs
- **Checkpoint import** — cursor-based replay with hash verification; diverging evidence pauses for a human; revisions, quarantined lines and cursor reported structurally; pilot checkpoint migration built in
- **Quarantine** — malformed lines isolated without advancing the cursor
- **Publish / recover** — atomic no-overwrite content-addressed store, orphan recovery with grace period
- **UDS JSON-RPC service** — `evidence.append/verify/import/publish/recover/status` plus `publish_blob`/`recover_blob`/`add_hold`/`release_hold` over a Unix domain socket, shared-secret auth, for Go/remote consumers

## Hard Boundaries

1. Evidence is **append-only and never overwritten**; eval/bench experiment data is refreshed on rerun. No shared storage or schema.
2. Evidence **records facts, never judges** — scoring and acceptance belong to `fusion-eval`.
3. eval/bench may optionally publish a run manifest as an evidence consumer — one-way, severable.

### Tamper vs Revision

Tampering is a line **below the checkpoint cursor** whose bytes changed after import — the import pauses for a human. A line with the same `event_id` but different content **above** the cursor is a **revision**: the console re-observes a fact with an evolved decision under the same event_id (its `event_id` derives from source + kind + stable fact keys only), so the new line is imported as additional evidence. Exact replays are no-ops.

## License

Proprietary — internal Fusion project.
