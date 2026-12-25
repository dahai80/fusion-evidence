import base64
import json
import os
import socket
import threading
import time
import uuid

import pytest

from fusion_evidence.server import (
    ERROR_METHOD,
    ERROR_UNAUTHORIZED,
    EvidenceService,
    client_call,
    serve,
)


def short_socket_path():
    # macOS limits AF_UNIX paths to ~104 chars; pytest tmp_path trees are
    # longer, so sockets live directly under /tmp with a unique name.
    return f"/tmp/fev-test-{uuid.uuid4().hex[:8]}.sock"


CONFIG = {
    "socket_path": None,
    "token_file": None,
    "journal": None,
    "state": None,
    "quarantine_dir": None,
    "store_root": None,
}


@pytest.fixture()
def service(tmp_path):
    cfg = dict(CONFIG)
    cfg["socket_path"] = short_socket_path()
    cfg["token_file"] = str(tmp_path / "token")
    cfg["journal"] = str(tmp_path / "j.jsonl")
    cfg["state"] = str(tmp_path / "state.json")
    cfg["quarantine_dir"] = str(tmp_path / "quar")
    cfg["store_root"] = str(tmp_path / "store")
    svc = EvidenceService(cfg)
    from fusion_evidence.server import _RPCHandler, _ThreadingUnixServer

    handler = type("BoundHandler", (_RPCHandler,), {"service": svc})
    server = _ThreadingUnixServer(cfg["socket_path"], handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield cfg
    server.shutdown()
    server.server_close()
    if os.path.exists(cfg["socket_path"]):
        os.unlink(cfg["socket_path"])


def call(cfg, method, params=None, token=None):
    return client_call(cfg["socket_path"], token, method, params or {})


def test_token_generated_with_0600(tmp_path):
    cfg = dict(CONFIG)
    cfg["socket_path"] = short_socket_path()
    cfg["token_file"] = str(tmp_path / "tok")
    for k in ("journal", "state", "quarantine_dir", "store_root"):
        cfg[k] = str(tmp_path / k)
    EvidenceService(cfg)
    import os

    assert oct(os.stat(cfg["token_file"]).st_mode & 0o777) == "0o600"
    token = open(cfg["token_file"]).read().strip()
    EvidenceService(cfg)  # second init must not rotate the token
    assert open(cfg["token_file"]).read().strip() == token


def test_append_and_status_roundtrip(service):
    cfg = service
    token = open(cfg["token_file"]).read().strip()
    r = call(
        cfg,
        "evidence.append",
        {"kind": "g1_decision", "source": "console", "payload": {"d": 1}},
        token,
    )
    assert r["result"]["seq"] == 1
    assert len(r["result"]["event_id"]) == 64
    r = call(cfg, "evidence.status", {}, token)
    assert r["result"]["chain_problems"] == []
    assert r["result"]["cursor"] == 0  # append does not advance the import cursor


def test_wrong_token_rejected(service):
    r = call(service, "evidence.status", {}, token="nope")
    assert r["error"]["code"] == ERROR_UNAUTHORIZED


def test_missing_token_rejected(service):
    r = client_call(service["socket_path"], None, "evidence.status", {})
    assert r["error"]["code"] == ERROR_UNAUTHORIZED


def test_unknown_method(service):
    token = open(service["token_file"]).read().strip()
    r = call(service, "evidence.nothing", {}, token)
    assert r["error"]["code"] == ERROR_METHOD


def test_import_via_service_and_pause_code(service):
    cfg = service
    token = open(cfg["token_file"]).read().strip()
    r = call(cfg, "evidence.import", {"format": "console"}, token)
    assert r["result"]["imported"] == 0  # empty journal imports nothing
    with open(cfg["journal"], "a", encoding="utf-8") as f:
        f.write("{broken\n")
    r = call(cfg, "evidence.import", {"format": "console"}, token)
    assert r["error"]["code"] == -32002
    assert "malformed" in r["error"]["message"]


def test_publish_recover_via_service(service):
    cfg = service
    token = open(cfg["token_file"]).read().strip()
    payload = base64.b64encode(b"evidence-bytes").decode()
    r = call(
        cfg, "evidence.publish", {"content_b64": payload, "ref": True, "meta": {"who": "t"}}, token
    )
    digest = r["result"]["digest"]
    assert len(digest) == 64
    r = call(cfg, "evidence.recover", {}, token)
    assert r["result"]["removed"] == []
    from fusion_evidence.store import Store

    assert Store(cfg["store_root"]).read(digest) == b"evidence-bytes"


def test_notification_gets_no_reply(service):
    # A request without id is a notification: server must not answer.
    request = {
        "jsonrpc": "2.0",
        "method": "evidence.append",
        "params": {"kind": "k", "source": "s"},
    }
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(1.0)
    sock.connect(service["socket_path"])
    try:
        sock.sendall(json.dumps(request).encode() + b"\n")
        with pytest.raises(socket.timeout):
            sock.recv(4096)
    finally:
        sock.close()


def test_serve_smoke_starts_and_cleans_socket(tmp_path):
    cfg = dict(CONFIG)
    cfg["socket_path"] = short_socket_path()
    cfg["token_file"] = str(tmp_path / "tok")
    cfg["journal"] = str(tmp_path / "j.jsonl")
    cfg["state"] = str(tmp_path / "state.json")
    cfg["quarantine_dir"] = str(tmp_path / "quar")
    cfg["store_root"] = str(tmp_path / "store")

    thread = threading.Thread(target=serve, args=(cfg,), daemon=True)
    thread.start()
    for _ in range(50):
        if os.path.exists(cfg["socket_path"]):
            break
        time.sleep(0.05)
    assert os.path.exists(cfg["socket_path"])
    token = open(cfg["token_file"]).read().strip()
    r = client_call(cfg["socket_path"], token, "evidence.status", {})
    assert r["result"]["chain_problems"] == []
