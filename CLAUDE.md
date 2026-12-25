# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

`fusion-evidence` is the monorepo's cross-cutting audit-evidence capability. It answers: "did this business action happen, was it tampered with, who is accountable?" — hash-chained records of G1 decisions, bids, deliveries. It consolidates three prior implementations:

| Source | What it contributed |
|---|---|
| `fusion-console/internal/server/businesspilot.go` | append-only JSONL pilot journal: fsync per append, `EventID = hash(source + stable fact keys)`, "journal is evidence, not authority" |
| `fusion-console/scripts/pilot_import.py` | checkpoint-cursor import: hash-verified replay, quarantine of malformed lines, `ImportPaused` on diverging evidence, exit codes 0 (match) / 1 (mismatch) / 2 (paused) |
| `factory-ai/internal/evidence/` | content-addressed immutable store: exclusive temp file, length + SHA-256 verify, fsync, atomic no-overwrite digest publication, parent-dir fsync, DB reference, orphan recovery (24h grace period) |

## Stack & Shape

- Python ≥ 3.12, **pure standard library** — no third-party runtime deps.
- **Library + CLI + UDS JSON-RPC service.** No TCP listener, no port: cross-language consumers use the Unix domain socket (`serve`), the monorepo IPC convention. A TCP surface would require registering in `architecture/port-registry.yaml` first (monorepo CI enforces) — do not add one without that.
- Lives in the shared root venv: `cd /Users/dahai/fusion && source .venv/bin/activate`.
- This directory is its own git repo (monorepo has no root `.git`).

## Hard Boundaries (do not let these erode)

1. **Retention model differs from eval/bench.** `fusion-eval` / `fusion-bench` hold experiment data — refreshed on rerun. Evidence is **append-only hash-chain, never overwritten**. No shared storage, no shared table/schema with eval/bench. This is the only real technical conflict point between the capability axes; keeping storage separate resolves it.
2. **Evidence never judges.** Hidden verification / scoring belongs to `fusion-eval`. Evidence records facts only: who, when, what, content hash. No scores, no verdicts, no acceptance decisions.
3. Optional one-way integration: eval/bench may publish a run manifest as an evidence consumer. Single direction, optional, severable at any time. Never the reverse.

## Core Invariants (inherited from the consolidated sources)

- Journal lines are one JSON object each, Unicode-safe, fsynced after each append; `event_id` derived from source + stable fact keys so the same fact seen twice keeps one identity while the same external id from a different source stays distinct.
- Import tamper check: every line below the cursor must remain byte-identical to the raw-line hash recorded at import time; any modification pauses the import (`ImportPaused`) for a human.
- Same event_id with different content **above** the cursor is a **revision**, not a pause: the console re-observes a fact with an evolved decision (e.g. G1 `review_candidate` → `blocked_scope`) under the same event_id — that is new evidence. Exact replays are no-ops.
- Malformed lines are quarantined verbatim with a reason; the cursor never advances past them. Quarantine is idempotent per (journal, line, reason).
- Publication is atomic no-overwrite: exclusive temp file → write → fsync → hardlink to digest path (fails if exists) → unlink temp → parent-dir fsync. Any failure leaves an orphan or nothing, never a partial object.
- Recovery removes stale temp files immediately and unreferenced content beyond the 24h grace period; referenced and young orphans survive. Crashes between publish and `add_ref` self-heal inside the window.
- Foreign journals (console `events.jsonl`) are consumed read-only via `adapters.py` (`import --format console`); fusion-evidence never writes them.

## Commands

```bash
cd /Users/dahai/fusion && source .venv/bin/activate

pytest tests/                            # all tests (asyncio_mode=auto)
pytest tests/test_journal.py::test_name -v   # single test
ruff check . && ruff format --check .    # lint (configure [tool.ruff] in pyproject.toml)
pip install -e ".[test]"                 # editable install with test extras
```

## Code Conventions (monorepo hard rules)

- 4-space indentation (multiples of 4 only). No docstrings — ever.
- Comments, log messages, error strings: **English only**.
- Every module includes logging for problem localization.
- `setuptools` build backend with `[tool.setuptools.packages.find]`; `[project.scripts]` registers the `fusion-evidence` CLI.
- Surgical changes; match existing style; simplicity first.
