import json
import threading
import urllib.error
import urllib.request
import uuid

import pytest

from fusion_evidence.server import EvidenceHTTPHandler, EvidenceService, _ThreadingHTTPServer


@pytest.fixture()
def http_service(tmp_path):
    cfg = {
        "socket_path": f"/tmp/fev-test-{uuid.uuid4().hex[:8]}.sock",
        "token_file": str(tmp_path / "token"),
        "journal": str(tmp_path / "j.jsonl"),
        "state": str(tmp_path / "state.json"),
        "quarantine_dir": str(tmp_path / "quar"),
        "store_root": str(tmp_path / "store"),
    }
    svc = EvidenceService(cfg)
    token = open(cfg["token_file"], encoding="utf-8").read().strip()
    server = _ThreadingHTTPServer(
        ("127.0.0.1", 0), type("Bound", (EvidenceHTTPHandler,), {"service": svc})
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", token, cfg
    server.shutdown()
    server.server_close()


def post(url, token, payload):
    req = urllib.request.Request(
        url + "/v1/evidence/append",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        return resp.status, json.loads(resp.read())


def test_http_append_returns_event_and_chain_hash(http_service):
    url, token, cfg = http_service
    status, body = post(
        url,
        token,
        {
            "kind": "stage",
            "source": "cowork-factory-ring",
            "payload": {"stage": "scout"},
            "fact_keys": {"stage": "str"},
        },
    )
    assert status == 200
    assert body["event_id"]
    assert body["chain_hash"]
    assert body["hash"] == body["chain_hash"]


def test_http_append_rejects_bad_token(http_service):
    url, token, _ = http_service
    with pytest.raises(urllib.error.HTTPError) as exc:
        post(url, "wrong-token", {"kind": "x", "source": "y"})
    assert exc.value.code == 401


def test_http_append_accepts_factory_node_shape(http_service):
    url, token, cfg = http_service
    req = urllib.request.Request(
        url + "/v1/evidence/append",
        data=json.dumps({"kind": "stage", "facts": {"stage": "scout"}}).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        body = json.loads(resp.read())
    assert body["event_id"] and body["chain_hash"]
    line = json.loads(open(cfg["journal"], encoding="utf-8").read().strip().split("\n")[0])
    assert line["kind"] == "stage" and line["payload"] == {"stage": "scout"}


def test_http_append_rejects_missing_kind(http_service):
    url, token, _ = http_service
    with pytest.raises(urllib.error.HTTPError) as exc:
        post(url, token, {"source": "y"})
    assert exc.value.code == 400


def test_http_unknown_path_404(http_service):
    url, token, _ = http_service
    req = urllib.request.Request(
        url + "/v1/other", data=b"{}", method="POST", headers={"Authorization": f"Bearer {token}"}
    )
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req)
    assert exc.value.code == 404


def test_http_append_persists_to_journal(http_service):
    url, token, cfg = http_service
    _, body = post(
        url, token, {"kind": "stage", "source": "cowork", "payload": {}, "fact_keys": {}}
    )
    line = json.loads(open(cfg["journal"], encoding="utf-8").read().strip().split("\n")[0])
    assert line["event_id"] == body["event_id"]
