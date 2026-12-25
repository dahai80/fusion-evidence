import json


from fusion_evidence.cli import main


def test_append_then_verify_ok(tmp_path):
    r = main(
        [
            "append",
            "--journal",
            str(tmp_path / "j.jsonl"),
            "--kind",
            "g1_decision",
            "--source",
            "console",
            "--fact-keys",
            '{"external_id": "E1"}',
            "--payload-file",
            str(_payload(tmp_path, {"decision": "accept"})),
        ]
    )
    assert r == 0
    assert main(["verify", "--journal", str(tmp_path / "j.jsonl")]) == 0


def _payload(tmp_path, obj):
    p = tmp_path / "payload.json"
    p.write_text(json.dumps(obj))
    return p


def test_verify_tampered_returns_1(tmp_path, capsys):
    jp = tmp_path / "j.jsonl"
    main(
        [
            "append",
            "--journal",
            str(jp),
            "--kind",
            "k",
            "--source",
            "s",
            "--payload-file",
            str(_payload(tmp_path, {})),
        ]
    )
    jp.write_text("garbage\n")
    assert main(["verify", "--journal", str(jp)]) == 1


def test_import_paused_returns_2(tmp_path):
    jp = tmp_path / "j.jsonl"
    main(
        [
            "append",
            "--journal",
            str(jp),
            "--kind",
            "k",
            "--source",
            "s",
            "--payload-file",
            str(_payload(tmp_path, {})),
        ]
    )
    with open(jp, "a") as f:
        f.write("{broken\n")
    r = main(
        [
            "import",
            "--journal",
            str(jp),
            "--state",
            str(tmp_path / "state.json"),
            "--quarantine-dir",
            str(tmp_path / "q"),
        ]
    )
    assert r == 2
    assert list((tmp_path / "q").iterdir())  # quarantined


def test_import_ok_returns_0(tmp_path):
    jp = tmp_path / "j.jsonl"
    main(
        [
            "append",
            "--journal",
            str(jp),
            "--kind",
            "k",
            "--source",
            "s",
            "--payload-file",
            str(_payload(tmp_path, {})),
        ]
    )
    r = main(
        [
            "import",
            "--journal",
            str(jp),
            "--state",
            str(tmp_path / "state.json"),
            "--quarantine-dir",
            str(tmp_path / "q"),
        ]
    )
    assert r == 0


def test_publish_recover_cli(tmp_path, capsys):
    pf = tmp_path / "blob.bin"
    pf.write_bytes(b"evidence")
    r = main(
        [
            "publish",
            "--root",
            str(tmp_path / "root"),
            "--file",
            str(pf),
            "--ref",
            "--meta",
            '{"who": "test"}',
        ]
    )
    assert r == 0
    digest = capsys.readouterr().out.strip()
    assert len(digest) == 64
    # referenced object survives recovery
    assert main(["recover", "--root", str(tmp_path / "root")]) == 0
    from fusion_evidence.store import Store

    assert Store(tmp_path / "root").read(digest) == b"evidence"


def test_status_reports_chain_health(tmp_path):
    jp = tmp_path / "j.jsonl"
    main(
        [
            "append",
            "--journal",
            str(jp),
            "--kind",
            "k",
            "--source",
            "s",
            "--payload-file",
            str(_payload(tmp_path, {})),
        ]
    )
    assert main(["status", "--journal", str(jp), "--state", str(tmp_path / "state.json")]) == 0
    jp.write_text("{}\n")
    assert main(["status", "--journal", str(jp), "--state", str(tmp_path / "state.json")]) == 1
