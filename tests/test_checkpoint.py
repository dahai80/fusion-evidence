import json

import pytest

from fusion_evidence.checkpoint import ImportPaused, Importer, load_state
from fusion_evidence.journal import Journal


def make_journal(tmp_path, n=3):
    j = Journal(tmp_path / "j.jsonl")
    for i in range(n):
        j.append("kind", "src", {"i": i}, {"external_id": f"E{i}"})
    return j


def test_import_happy_path(tmp_path):
    j = make_journal(tmp_path)
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    events = imp.run()
    assert len(events) == 3
    state = load_state(tmp_path / "state.json")
    assert state["cursor"] == 3
    assert len(state["ledger"]) == 3


def test_replay_is_noop(tmp_path):
    j = make_journal(tmp_path)
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    assert len(imp.run()) == 3
    assert imp.run() == []


def test_cursor_resumes_after_restart(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.append("kind", "src", {"i": 0}, {"external_id": "E0"})
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    assert len(imp.run()) == 1
    j.append("kind", "src", {"i": 1}, {"external_id": "E1"})
    events = imp.run()
    assert len(events) == 1
    assert events[0]["fact_keys"]["external_id"] == "E1"


def test_malformed_line_quarantined_and_pauses(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.append("kind", "src", {"i": 0}, {"external_id": "E0"})
    with open(path, "a", encoding="utf-8") as f:
        f.write("{broken json\n")
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    with pytest.raises(ImportPaused):
        imp.run()
    entries = list(imp.quarantine.entries())
    assert len(entries) == 1
    assert entries[0]["reason"] == "malformed JSON"
    assert entries[0]["raw"] == "{broken json"
    # cursor did not advance past the quarantined line
    assert load_state(tmp_path / "state.json")["cursor"] == 0


def test_diverging_evidence_pauses(tmp_path):
    j = make_journal(tmp_path, n=2)
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    imp.run()
    # Rewrite the second line with the same event_id but different content.
    path = tmp_path / "j.jsonl"
    lines = path.read_text().splitlines()
    rec = json.loads(lines[1])
    rec["payload"] = {"i": 999}
    lines[1] = json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(ImportPaused, match="diverging evidence"):
        imp.run()


def test_duplicate_event_across_lines_is_deduped(tmp_path):
    # Same identity (source + fact keys) seen twice in one journal: the
    # replay line is a no-op, not an import and not a pause.
    j = Journal(tmp_path / "j.jsonl")
    j.append("kind", "src", {"i": 0}, {"external_id": "E0"})
    j.append("kind", "src", {"i": 0}, {"external_id": "E0"})
    imp = Importer(j, tmp_path / "state.json", tmp_path / "quar")
    events = imp.run()
    assert len(events) == 1
