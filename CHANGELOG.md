# Changelog

All notable changes to this project are documented in this file. Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.4] - 2026-12-26

### Added

- Loopback-only HTTP evidence plane for the cowork factory_ring live mode (fusion-cowork#916): with `http_port` set in the service config, `serve` additionally listens on `127.0.0.1:<http_port>` (host hard-coded, config cannot move it off loopback) and serves the one method the factory nodes need, `POST /v1/evidence/append` with body `{"kind", "source", "payload", "fact_keys"}`. Auth reuses the UDS shared secret as `Authorization: Bearer <token>`; error codes map to HTTP status (401/400/404/409/413/500); bodies capped at 1 MiB. The reply adds `chain_hash` (alias of the journal record `hash`) to match the field the factory node parses. Six new HTTP surface tests; 69 total passing.

## [0.1.3] - 2026-12-26

### Fixed

- `migrate_pilot_state` misread real `pilot_import` checkpoints on three axes, failing every deployed state file with "diverging evidence": pilot line hashes are `sha256(json.dumps(line))` (double-encoded string, not raw text), pilot checkpoint keys are 0-based physical line numbers counting blank lines, and the migrated ledger must be keyed by `Importer`'s 1-based non-blank ordinal so the next import does not pause as tampered. Migration now reads the journal physically to verify against the pilot formula, then re-keys by ordinal. Regression test builds a checkpoint with real pilot hashes; the pre-fix code failed it.

[0.1.4]: https://github.com/dahai80/fusion-evidence/releases/tag/v0.1.4
[0.1.3]: https://github.com/dahai80/fusion-evidence/releases/tag/v0.1.3

## [0.1.2] - 2026-12-25

### Added

- Richer import result (#3): `Importer.run()` returns `ImportResult(events, revisions, quarantined, cursor)` — revisions (same event_id, evolved content) and quarantined lines are now structured data, not log lines. `evidence.import` over the service returns the same fields; CLI `import` prints them.
- Malformed-line policy (#3): `Importer(..., on_malformed="pause"|"skip")` — `pause` (default) stops at the malformed line; `skip` quarantines it, parks the cursor just before it, and keeps importing the rest (the retired `pilot_import` contract). CLI flag `--on-malformed`.
- Pilot checkpoint migration (#3): `migrate_pilot_state()` converts the retired pilot_import state shape (`cursor` = next index, different content-hash formula) by re-baselining from the journal — every line below the pilot cursor is re-verified and event hashes recomputed with this module's formula; a raw-hash mismatch pauses as tampering.
- Blob store contract (#4): `Store.publish_blob(data, tenant_id, expected_sha256, expected_length, hold_refs, meta)` — declared sha256/length checked before anything is written (mismatch = fail-visible `EvidenceCorrupt`), tenant-scoped records, legal holds; same bytes from two tenants share one blob. `Store.add_hold` / `Store.release_hold` manage the hold lifecycle; held objects are never purgeable.
- Typed recovery (#4): `Store.recover()` returns `RecoveryReport(removed_orphans, grace_kept, unrecorded_loss, incomplete_purge)` matching the factory-ai categories; `unrecorded_loss` (referenced digest with no blob file) is fail-visible for audit. `incomplete_purge` stays in the contract for parity — the file store's purge is a single unlink, so the category is always empty here.
- Service methods (#4): `evidence.publish_blob`, `evidence.recover_blob`, `evidence.add_hold`, `evidence.release_hold`; declared-mismatch failures surface as JSON-RPC error `-32003`.

### Changed

- `evidence.recover` still returns the flat `removed[]` list; `evidence.recover_blob` returns the typed report.

[0.1.1]: https://github.com/dahai80/fusion-evidence/releases/tag/v0.1.1
[0.1.2]: https://github.com/dahai80/fusion-evidence/releases/tag/v0.1.2

## [0.1.1] - 2026-12-25

### Added

- UDS JSON-RPC 2.0 service surface for cross-language consumers (`fusion-evidence serve --config service.json`): `evidence.append`, `evidence.verify`, `evidence.import`, `evidence.publish`, `evidence.recover`, `evidence.status` over a Unix domain socket, newline-delimited framing. Monorepo-convention transport (fusion-memory precedent) — 100% offline, no TCP port, no port-registry entry.
- Shared-secret auth: 0600 token file auto-generated on first start, never rotated; per-request token check with constant-time comparison; wrong/missing token rejected with code -32001.
- Import pause surfaced over the wire as JSON-RPC error -32002 (library `ImportPaused` unchanged).
- Notifications (requests without `id`) receive no reply; stale sockets from crashed runs are removed on restart.

[0.1.0]: https://github.com/dahai80/fusion-evidence/releases/tag/v0.1.0
[0.1.1]: https://github.com/dahai80/fusion-evidence/releases/tag/v0.1.1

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
