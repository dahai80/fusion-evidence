# fusion-evidence

Cross-cutting audit-evidence capability for the Fusion monorepo: append-only, tamper-evident hash-chain journal, checkpoint-cursor import, quarantine, and content-addressed publish/recover.

Answers one question: *did this business action happen, was it tampered with, who is accountable?*

## Status

v0.1.0 — working skeleton: all four capabilities implemented, 27 tests passing, stdlib-only.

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

# Publish bytes into the content-addressed store and record a reference
cat evidence.bin | fusion-evidence publish --root data/store --ref --meta '{"run": "r1"}'

# Remove orphans past the 24h grace period and stale temp files
fusion-evidence recover --root data/store

# Cursor + chain health
fusion-evidence status --journal data/journal.jsonl --state data/state.json
```

## Design

Architecture, hard boundaries with `fusion-eval` / `fusion-bench`, and core invariants: see [CLAUDE.md](CLAUDE.md).

Layout: `src/fusion_evidence/` — `journal.py` (append-only hash chain), `checkpoint.py` (cursor import, diverging-evidence pause), `quarantine.py` (preserved malformed lines), `store.py` (content-addressed publish/recover), `cli.py`. Tests in `tests/`.

## Scope

- **Hash-chain journal** — append-only JSONL, fsync per append, derived event IDs
- **Checkpoint import** — cursor-based replay with hash verification; diverging evidence pauses for a human
- **Quarantine** — malformed lines isolated without advancing the cursor
- **Publish / recover** — atomic no-overwrite content-addressed store, orphan recovery with grace period

## Hard Boundaries

1. Evidence is **append-only and never overwritten**; eval/bench experiment data is refreshed on rerun. No shared storage or schema.
2. Evidence **records facts, never judges** — scoring and acceptance belong to `fusion-eval`.
3. eval/bench may optionally publish a run manifest as an evidence consumer — one-way, severable.

## License

Proprietary — internal Fusion project.
