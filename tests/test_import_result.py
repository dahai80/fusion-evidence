import hashlib
import json

import pytest

from fusion_evidence.checkpoint import ImportPaused, Importer, load_state, migrate_pilot_state
from fusion_evidence.journal import Journal


def pilot_line_hash(raw):
    # pilot_import._content_hash applied to a raw line string: json.dumps
    # re-encodes the string before hashing (double-encoded vs raw text).
    return hashlib.sha256(
        json.dumps(raw, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def make_journal(tmp_path, n=3):
    j = Journal(tmp_path / "j.jsonl")
    for i in range(n):
        j.append("kind", "src", {"i": i}, {"external_id": f"E{i}"})
    return j


def test_import_result_reports_revisions(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.append("g1_decision", "workbench", {"decision": "review"}, {"external_id": "E1"})
    j.append("g1_decision", "workbench", {"decision": "blocked"}, {"external_id": "E1"})
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    result = imp.run()
    assert len(result.events) == 2
    assert len(result.revisions) == 1
    rev = result.revisions[0]
    assert rev["event_id"] == result.events[0]["event_id"]
    assert rev["line_no"] == 2
    assert rev["revision"] == 2
    assert result.quarantined == []
    assert result.cursor == 2


def test_import_result_reports_exact_replay_as_neither(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.append("kind", "src", {"i": 0}, {"external_id": "E0"})
    j.append("kind", "src", {"i": 0}, {"external_id": "E0"})
    result = Importer(j, tmp_path / "state.json", tmp_path / "quar").run()
    assert len(result.events) == 1
    assert result.revisions == []


def test_on_malformed_pause_default(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.append("kind", "src", {"i": 0}, {"external_id": "E0"})
    with open(path, "a", encoding="utf-8") as f:
        f.write("{broken\n")
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    with pytest.raises(ImportPaused):
        imp.run()


def test_on_malformed_skip_keeps_importing_and_holds_cursor(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.append("kind", "src", {"i": 0}, {"external_id": "E0"})
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar", on_malformed="skip")
    imp.run()
    j.append("kind", "src", {"i": 1}, {"external_id": "E1"})
    with open(path, "a", encoding="utf-8") as f:
        f.write("{broken\n")
    j.append("kind", "src", {"i": 2}, {"external_id": "E2"})
    result = imp.run()
    assert len(result.quarantined) == 1
    assert result.quarantined[0]["reason"] == "malformed JSON"
    # the event after the malformed line is still imported
    imported_ids = [e["fact_keys"]["external_id"] for e in result.events]
    assert "E2" in imported_ids
    # cursor is parked just before the quarantined line, never past it
    state = load_state(tmp_path / "state.json")
    assert state["cursor"] == 2
    # next run: quarantined line re-examined (idempotent), no false tamper
    result2 = imp.run()
    assert len(result2.events) == 0
    entries = list(imp.quarantine.entries())
    assert len(entries) == 1  # quarantine dedupe
    assert load_state(tmp_path / "state.json")["cursor"] == 2


def test_migrate_pilot_state_rebaselines_from_journal(tmp_path):
    j = make_journal(tmp_path, n=3)
    # pilot shape: cursor is the NEXT line index; content hashes use the
    # pilot formula — deliberately different from ours.
    pilot_state = {
        "cursor": 2,
        "event_hashes": {"not-our-formula": "deadbeef"},
        "line_hashes": {"1": None},
    }
    del pilot_state["line_hashes"]["1"]
    pilot_path = tmp_path / "pilot-state.json"
    pilot_path.write_text(json.dumps(pilot_state))
    state = migrate_pilot_state(pilot_path, j, tmp_path / "state.json", tmp_path / "quar")
    assert state["cursor"] == 2
    assert len(state["events"]) == 2  # lines 1 and 2 re-baselined
    # migrated state is directly usable: next run imports only line 3
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    result = imp.run()
    assert len(result.events) == 1
    assert result.cursor == 3


def test_migrate_pilot_state_accepts_real_pilot_line_hashes(tmp_path):
    # Regression: a real pilot_import checkpoint records line hashes with
    # the pilot formula (json.dumps of the raw line string, then sha256).
    # Migration must compare against that formula, not raw-text sha256, or
    # every deployed checkpoint pauses as diverging evidence.
    j = make_journal(tmp_path, n=3)
    lines = (tmp_path / "j.jsonl").read_text().split("\n")
    pilot_state = {
        "cursor": 2,
        "event_hashes": {},
        "line_hashes": {"0": pilot_line_hash(lines[0]), "1": pilot_line_hash(lines[1])},
    }
    pilot_path = tmp_path / "pilot-state.json"
    pilot_path.write_text(json.dumps(pilot_state))
    state = migrate_pilot_state(pilot_path, j, tmp_path / "state.json", tmp_path / "quar")
    assert state["cursor"] == 2
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    result = imp.run()
    assert len(result.events) == 1


def test_migrate_pilot_state_detects_tampering(tmp_path):
    j = make_journal(tmp_path, n=2)
    pilot_state = {
        "cursor": 2,
        "event_hashes": {},
        "line_hashes": {"1": "0" * 64},
    }
    pilot_path = tmp_path / "pilot-state.json"
    pilot_path.write_text(json.dumps(pilot_state))
    with pytest.raises(ImportPaused, match="changed after import"):
        migrate_pilot_state(pilot_path, j, tmp_path / "state.json", tmp_path / "quar")


def test_unknown_policy_rejected(tmp_path):
    with pytest.raises(ValueError, match="on_malformed"):
        Importer(
            make_journal(tmp_path), tmp_path / "s.json", tmp_path / "q", on_malformed="explode"
        )
