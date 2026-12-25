import json

import pytest

from fusion_evidence.journal import Journal, JournalError, derive_event_id


def test_append_and_read_roundtrip(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    rec = j.append("g1_decision", "console", {"decision": "accept"}, {"external_id": "E1"})
    assert rec["seq"] == 1
    recs = [r for _, _, r in j.lines()]
    assert len(recs) == 1
    assert recs[0]["payload"] == {"decision": "accept"}
    assert recs[0]["kind"] == "g1_decision"


def test_event_id_identity_rules():
    a = derive_event_id("console", {"external_id": "E1"})
    b = derive_event_id("console", {"external_id": "E1"})
    c = derive_event_id("email", {"external_id": "E1"})
    d = derive_event_id("console", {"external_id": "E2"})
    assert a == b
    assert a != c
    assert a != d


def test_chain_links_and_verify_ok(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    for i in range(5):
        j.append("kind", "src", {"i": i}, {"external_id": f"E{i}"})
    assert j.verify() == []


def test_tamper_detected(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.append("kind", "src", {"i": 1}, {"external_id": "E1"})
    j.append("kind", "src", {"i": 2}, {"external_id": "E2"})
    lines = path.read_text().splitlines()
    rec = json.loads(lines[0])
    rec["payload"]["i"] = 999
    lines[0] = json.dumps(rec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    path.write_text("\n".join(lines) + "\n")
    problems = Journal(path).verify()
    assert any("line 1" in p and "hash mismatch" in p for p in problems)


def test_deletion_detected(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.append("kind", "src", {"i": 1}, {"external_id": "E1"})
    j.append("kind", "src", {"i": 2}, {"external_id": "E2"})
    lines = path.read_text().splitlines()
    path.write_text(lines[1] + "\n")
    problems = Journal(path).verify()
    assert len(problems) >= 2  # seq gap + prev link mismatch


def test_append_onto_broken_chain_fails_loudly(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.append("kind", "src", {"i": 1}, {"external_id": "E1"})
    path.write_text("not json\n")
    with pytest.raises(JournalError):
        Journal(path).append("kind", "src", {}, {})


def test_unicode_safe(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.append("kind", "src", {"note": "中文内容"}, {"external_id": "外部1"})
    assert Journal(tmp_path / "j.jsonl").verify() == []
