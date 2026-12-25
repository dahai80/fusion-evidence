import json

import pytest

from fusion_evidence.adapters import ConsolePilotJournal
from fusion_evidence.checkpoint import ImportPaused, Importer, event_hash, load_state

# Line shaped exactly like businesspilot.go writes it.
CONSOLE_LINE = (
    '{"event_id":"ee168a5948da8c331ae350b3","kind":"g1_decision",'
    '"source":"workbench","tenant_id":"default",'
    '"occurred_at":"2026-12-24T20:44:04.847763Z",'
    '"facts":{"decision":"review_candidate","external_id":"freelancer:40861660",'
    '"phase":"P1A","reasons":null}}'
)


def write_journal(tmp_path, lines):
    p = tmp_path / "events.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ConsolePilotJournal(p)


def test_console_import_roundtrip(tmp_path):
    src = write_journal(tmp_path, [CONSOLE_LINE])
    imp = Importer(src, tmp_path / "state.json", tmp_path / "quar")
    events = imp.run()
    assert len(events) == 1
    assert events[0]["event_id"] == "ee168a5948da8c331ae350b3"
    assert events[0]["facts"]["external_id"] == "freelancer:40861660"
    assert load_state(tmp_path / "state.json")["cursor"] == 1


def test_console_replay_noop_despite_new_occurred_at(tmp_path):
    # Same fact re-observed: identical event_id, later occurred_at, new
    # line hash. Replay must be a no-op, not a divergence.
    line2 = CONSOLE_LINE.replace("20:44:04", "23:59:59")
    assert line2 != CONSOLE_LINE
    src = write_journal(tmp_path, [CONSOLE_LINE, line2])
    imp = Importer(src, tmp_path / "state.json", tmp_path / "quar")
    events = imp.run()
    assert len(events) == 1  # second line deduped


def test_console_facts_evolution_imported_as_revision(tmp_path):
    # Console re-observes the same external fact with an evolved decision
    # (same event_id, new facts): imported as a revision, not a pause.
    src = write_journal(tmp_path, [CONSOLE_LINE])
    imp = Importer(src, tmp_path / "state.json", tmp_path / "quar")
    imp.run()
    evolved = json.loads(CONSOLE_LINE)
    evolved["facts"]["decision"] = "blocked_scope"
    src = write_journal(tmp_path, [CONSOLE_LINE, json.dumps(evolved, sort_keys=True)])
    imp = Importer(src, tmp_path / "state.json", tmp_path / "quar")
    events = imp.run()
    assert len(events) == 1
    assert events[0]["facts"]["decision"] == "blocked_scope"
    assert len(load_state(tmp_path / "state.json")["events"]["ee168a5948da8c331ae350b3"]) == 2


def test_console_line_modified_after_import_pauses(tmp_path):
    src = write_journal(tmp_path, [CONSOLE_LINE])
    imp = Importer(src, tmp_path / "state.json", tmp_path / "quar")
    imp.run()
    mutated = json.loads(CONSOLE_LINE)
    mutated["facts"]["decision"] = "accepted"
    src = write_journal(tmp_path, [json.dumps(mutated, sort_keys=True)])
    imp = Importer(src, tmp_path / "state.json", tmp_path / "quar")
    with pytest.raises(ImportPaused, match="changed after import"):
        imp.run()


def test_console_malformed_line_quarantined(tmp_path):
    src = write_journal(tmp_path, [CONSOLE_LINE, "{broken"])
    imp = Importer(src, tmp_path / "state.json", tmp_path / "quar")
    with pytest.raises(ImportPaused, match="malformed"):
        imp.run()
    entries = list(imp.quarantine.entries())
    assert entries[0]["raw"] == "{broken"
    assert load_state(tmp_path / "state.json")["cursor"] == 1


def test_event_hash_ignores_time_not_tenant():
    a = json.loads(CONSOLE_LINE)
    b = json.loads(CONSOLE_LINE)
    b["occurred_at"] = "2030-01-01T00:00:00Z"
    assert event_hash(a) == event_hash(b)
    c = json.loads(CONSOLE_LINE)
    c["tenant_id"] = "other"
    assert event_hash(a) != event_hash(c)


def test_console_missing_file_imports_nothing(tmp_path):
    src = ConsolePilotJournal(tmp_path / "nope.jsonl")
    imp = Importer(src, tmp_path / "state.json", tmp_path / "quar")
    result = imp.run()
    assert len(result.events) == 0
    assert result.cursor == 0
