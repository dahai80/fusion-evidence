# Changelog

All notable changes to this project are documented in this file. Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0] - 2026-12-25

### Added

- Append-only hash-chain journal: one JSON object per line, fsync per append, derived event identity (source + stable fact keys), chain verification detecting tamper, deletion and seq gaps.
- Checkpoint-cursor import with atomic state persistence: raw-line-hash tamper check below the cursor (pauses for a human), exact-replay dedupe, revision semantics for same-id/different-content lines, progress persisted before every pause.
- Quarantine of malformed lines: verbatim preservation with reason, idempotent per (journal, line, reason), cursor never advances past a quarantined line.
- Content-addressed immutable store: atomic no-overwrite publish (exclusive temp file, fsync, hardlink), content-hash verification on read, reference ledger, recovery removing stale temp files and orphans past a 24h grace period.
- Foreign-journal adapter: read-only import of fusion-console pilot journals (`events.jsonl`) via `import --format console`.
- `fusion-evidence` CLI: `append`, `verify`, `import`, `publish`, `recover`, `status` (exit codes 0/1/2).
- CI workflow (ruff + pytest, Python 3.12/3.13).

### Verified

- Real fusion-console pilot journal end-to-end: 80 lines -> 40 events (20 identities, 20 revisions), replay-clean, zero quarantined.

[0.1.0]: https://github.com/dahai80/fusion-evidence/releases/tag/v0.1.0
