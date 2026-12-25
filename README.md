# fusion-evidence

Cross-cutting audit-evidence capability for the Fusion monorepo: append-only, tamper-evident hash-chain journal, checkpoint-cursor import, quarantine, and content-addressed publish/recover.

Answers one question: *did this business action happen, was it tampered with, who is accountable?*

## Status

Design phase. See [CLAUDE.md](CLAUDE.md) for architecture, hard boundaries with `fusion-eval` / `fusion-bench`, and core invariants.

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
