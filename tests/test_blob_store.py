import base64
import hashlib
import os
import threading
import time

import pytest

from fusion_evidence.server import (
    ERROR_DECLARED_MISMATCH,
    _RPCHandler,
    _ThreadingUnixServer,
    EvidenceService,
    client_call,
)
from fusion_evidence.store import EvidenceCorrupt, RecoveryReport, Store, StoreError


def test_publish_blob_records_tenant_and_holds(tmp_path):
    s = Store(tmp_path / "root")
    data = b"tenant blob"
    digest = s.publish_blob(data, tenant_id="t1", hold_refs=["hold-a"])
    assert digest == hashlib.sha256(data).hexdigest()
    records = Store(tmp_path / "root").refs()[digest]["records"]
    assert records[0]["tenant_id"] == "t1"
    assert records[0]["hold_refs"] == ["hold-a"]
    assert s.read(digest) == data


def test_publish_blob_same_bytes_two_tenants_share_one_blob(tmp_path):
    s = Store(tmp_path / "root")
    d1 = s.publish_blob(b"same", tenant_id="t1")
    d2 = s.publish_blob(b"same", tenant_id="t2")
    assert d1 == d2
    records = s.refs()[d1]["records"]
    assert [r["tenant_id"] for r in records] == ["t1", "t2"]


def test_declared_sha256_mismatch_fail_visible(tmp_path):
    s = Store(tmp_path / "root")
    data = b"payload"
    with pytest.raises(EvidenceCorrupt, match="declared sha256 mismatch"):
        s.publish_blob(data, tenant_id="t1", expected_sha256="0" * 64)
    # nothing written, nothing referenced
    assert not os.path.exists(s._path_for(hashlib.sha256(data).hexdigest()))
    assert s.refs() == {}


def test_declared_length_mismatch_fail_visible(tmp_path):
    s = Store(tmp_path / "root")
    with pytest.raises(EvidenceCorrupt, match="declared length mismatch"):
        s.publish_blob(b"payload", tenant_id="t1", expected_length=99)


def test_add_release_hold(tmp_path):
    s = Store(tmp_path / "root")
    d = s.publish_blob(b"held", tenant_id="t1")
    s.add_hold(d, "dispute-1", tenant_id="t1")
    assert s.refs()[d]["records"][0]["hold_refs"] == ["dispute-1"]
    s.release_hold(d, "dispute-1", tenant_id="t1")
    assert s.refs()[d]["records"][0]["hold_refs"] == []


def test_add_hold_requires_existing_ref(tmp_path):
    s = Store(tmp_path / "root")
    with pytest.raises(StoreError, match="not referenced"):
        s.add_hold("f" * 64, "h1")


def test_recover_blob_typed_report(tmp_path):
    s = Store(tmp_path / "root")
    keep = s.publish_blob(b"referenced", tenant_id="t1")
    young = s.publish(b"young orphan")
    old = s.publish(b"old orphan")
    past = time.time() - 25 * 3600
    os.utime(s._path_for(old), (past, past))
    report = s.recover()
    assert isinstance(report, RecoveryReport)
    assert f"{old[:2]}/{old}" in report.removed_orphans
    assert f"{young[:2]}/{young}" in report.grace_kept
    assert report.unrecorded_loss == []
    assert report.incomplete_purge == []
    assert s.read(keep) == b"referenced"


def test_unrecorded_loss_fail_visible(tmp_path):
    s = Store(tmp_path / "root")
    d = s.publish_blob(b"lost", tenant_id="t1")
    os.unlink(s._path_for(d))
    report = s.recover()
    assert report.unrecorded_loss == [d]
    assert report.removed_orphans == []


def test_legacy_ref_shape_still_recovers(tmp_path):
    s = Store(tmp_path / "root")
    d = s.publish(b"legacy")
    s.add_ref(d)
    report = s.recover()
    assert report.unrecorded_loss == []
    assert s.read(d) == b"legacy"


def test_recovery_report_removed_property_compat():
    r = RecoveryReport(removed_orphans=["a"])
    assert r.removed == ["a"]


@pytest.fixture()
def service(tmp_path):
    cfg = {
        "socket_path": f"/tmp/fev-blob-{os.getpid()}-{threading.get_ident()}.sock",
        "token_file": str(tmp_path / "token"),
        "journal": str(tmp_path / "j.jsonl"),
        "state": str(tmp_path / "state.json"),
        "quarantine_dir": str(tmp_path / "quar"),
        "store_root": str(tmp_path / "store"),
    }
    svc = EvidenceService(cfg)
    handler = type("BoundHandler", (_RPCHandler,), {"service": svc})
    server = _ThreadingUnixServer(cfg["socket_path"], handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield cfg
    server.shutdown()
    server.server_close()
    if os.path.exists(cfg["socket_path"]):
        os.unlink(cfg["socket_path"])


def test_service_publish_blob_with_declared_hash(service):
    token = open(service["token_file"]).read().strip()
    data = b"go-daemon-blob"
    r = client_call(
        service["socket_path"],
        token,
        "evidence.publish_blob",
        {
            "content_b64": base64.b64encode(data).decode(),
            "tenant_id": "factory",
            "expected_sha256": hashlib.sha256(data).hexdigest(),
            "expected_length": len(data),
            "hold_refs": ["legal-1"],
        },
    )
    digest = r["result"]["digest"]
    assert r["result"]["bytes"] == len(data)
    r = client_call(
        service["socket_path"],
        token,
        "evidence.add_hold",
        {"digest": digest, "hold_id": "d-2", "tenant_id": "factory"},
    )
    assert r["result"]["held"] is True
    r = client_call(
        service["socket_path"],
        token,
        "evidence.release_hold",
        {"digest": digest, "hold_id": "d-2", "tenant_id": "factory"},
    )
    assert r["result"]["held"] is False
    r = client_call(service["socket_path"], token, "evidence.recover_blob", {})
    assert r["result"]["unrecorded_loss"] == []
    assert r["result"]["incomplete_purge"] == []


def test_service_declared_mismatch_error_code(service):
    token = open(service["token_file"]).read().strip()
    r = client_call(
        service["socket_path"],
        token,
        "evidence.publish_blob",
        {
            "content_b64": base64.b64encode(b"x").decode(),
            "tenant_id": "t",
            "expected_sha256": "0" * 64,
        },
    )
    assert r["error"]["code"] == ERROR_DECLARED_MISMATCH
