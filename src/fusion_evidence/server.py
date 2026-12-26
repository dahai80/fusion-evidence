# UDS JSON-RPC 2.0 service surface for cross-language consumers (Go daemons,
# remote operators). Transport: newline-delimited JSON-RPC over a Unix domain
# socket — monorepo convention (fusion-memory precedent), 100% offline, no
# TCP port and therefore no port-registry entry. Auth: shared secret in a
# 0600 token file next to the config; every request must carry it. Journal
# writes and store mutations serialize on one lock; reads run lock-free.

import base64
import http.server
import json
import logging
import os
import secrets
import socketserver
import threading

from .adapters import ConsolePilotJournal
from .checkpoint import ImportPaused, Importer, load_state
from .journal import Journal
from .store import EvidenceCorrupt, Store

logger = logging.getLogger(__name__)

ERROR_PARSE = -32700
ERROR_REQUEST = -32600
ERROR_METHOD = -32601
ERROR_INTERNAL = -32603
ERROR_UNAUTHORIZED = -32001
ERROR_PAUSED = -32002
ERROR_DECLARED_MISMATCH = -32003

REQUIRED_CONFIG = ("socket_path", "token_file", "journal", "state", "quarantine_dir", "store_root")


class RPCError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _read_token(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip()


def ensure_token(path):
    # Generate the shared secret on first start; never overwrite an
    # existing token (operators may have already distributed it).
    if os.path.exists(path):
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, secrets.token_hex(32).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    logger.info("generated service token at %s", path)


class EvidenceService:
    # Request dispatch + one big lock for everything that mutates the
    # journal, the checkpoint state or the store. Verify and status are
    # read-only and run without the lock.

    def __init__(self, config):
        missing = [k for k in REQUIRED_CONFIG if not config.get(k)]
        if missing:
            raise ValueError(f"service config missing keys: {', '.join(missing)}")
        self.config = config
        self._lock = threading.Lock()
        ensure_token(config["token_file"])
        self._token = _read_token(config["token_file"])

    def dispatch(self, method, params, token):
        if not secrets.compare_digest(str(token or ""), self._token):
            raise RPCError(ERROR_UNAUTHORIZED, "unauthorized")
        handler = {
            "evidence.append": self._h_append,
            "evidence.verify": self._h_verify,
            "evidence.import": self._h_import,
            "evidence.publish": self._h_publish,
            "evidence.recover": self._h_recover,
            "evidence.status": self._h_status,
            "evidence.publish_blob": self._h_publish_blob,
            "evidence.recover_blob": self._h_recover_blob,
            "evidence.add_hold": self._h_add_hold,
            "evidence.release_hold": self._h_release_hold,
        }.get(method)
        if handler is None:
            raise RPCError(ERROR_METHOD, f"method not found: {method}")
        return handler(params or {})

    def _h_append(self, params):
        journal = Journal(self.config["journal"])
        with self._lock:
            rec = journal.append(
                params["kind"],
                params["source"],
                params.get("payload") or {},
                params.get("fact_keys") or {},
            )
        return {"event_id": rec["event_id"], "seq": rec["seq"], "hash": rec["hash"]}

    def _h_verify(self, params):
        problems = Journal(self.config["journal"]).verify()
        return {"ok": not problems, "problems": problems}

    def _h_import(self, params):
        fmt = params.get("format") or "fusion"
        source = (
            Journal(self.config["journal"])
            if fmt == "fusion"
            else ConsolePilotJournal(self.config["journal"])
        )
        with self._lock:
            try:
                events = Importer(source, self.config["state"], self.config["quarantine_dir"]).run()
            except ImportPaused as e:
                raise RPCError(ERROR_PAUSED, str(e)) from e
        return {"imported": len(events), "cursor": load_state(self.config["state"])["cursor"]}

    def _h_publish(self, params):
        data = base64.b64decode(params.get("content_b64", ""), validate=True)
        store = Store(self.config["store_root"])
        with self._lock:
            digest = store.publish(data)
            if params.get("ref"):
                store.add_ref(digest, meta=params.get("meta"))
        return {"digest": digest, "bytes": len(data)}

    def _h_recover(self, params):
        with self._lock:
            report = Store(self.config["store_root"]).recover()
        return {"removed": report.removed}

    def _h_publish_blob(self, params):
        data = base64.b64decode(params.get("content_b64", ""), validate=True)
        store = Store(self.config["store_root"])
        with self._lock:
            digest = store.publish_blob(
                data,
                tenant_id=params.get("tenant_id") or "default",
                expected_sha256=params.get("expected_sha256"),
                expected_length=params.get("expected_length"),
                hold_refs=params.get("hold_refs"),
                meta=params.get("meta"),
            )
        return {"digest": digest, "bytes": len(data)}

    def _h_recover_blob(self, params):
        with self._lock:
            report = Store(self.config["store_root"]).recover()
        return report.to_dict()

    def _h_add_hold(self, params):
        store = Store(self.config["store_root"])
        with self._lock:
            store.add_hold(params["digest"], params["hold_id"], params.get("tenant_id"))
        return {"digest": params["digest"], "hold_id": params["hold_id"], "held": True}

    def _h_release_hold(self, params):
        store = Store(self.config["store_root"])
        with self._lock:
            store.release_hold(params["digest"], params["hold_id"], params.get("tenant_id"))
        return {"digest": params["digest"], "hold_id": params["hold_id"], "held": False}

    def _h_status(self, params):
        state = load_state(self.config["state"])
        problems = Journal(self.config["journal"]).verify()
        return {
            "cursor": state["cursor"],
            "ledger_size": len(state["events"]),
            "chain_problems": problems,
        }


class _RPCHandler(socketserver.StreamRequestHandler):
    service = None  # injected by serve()

    def handle(self):
        peer = self.client_address
        for raw in self.rfile:
            if not raw.strip():
                continue
            response = self._handle_line(raw, peer)
            if response is not None:
                self.wfile.write(json.dumps(response).encode("utf-8") + b"\n")
                self.wfile.flush()

    def _handle_line(self, raw, peer):
        req_id = None
        is_notification = False
        try:
            request = json.loads(raw)
            if not isinstance(request, dict) or "method" not in request:
                return self._error(req_id, ERROR_REQUEST, "invalid request object")
            req_id = request.get("id")
            is_notification = "id" not in request
            params = request.get("params") or {}
            if not isinstance(params, dict):
                return self._error(req_id, ERROR_REQUEST, "params must be an object")
            token = params.pop("token", None)
            result = self.service.dispatch(request["method"], params, token)
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except RPCError as e:
            if is_notification:
                return None
            return self._error(req_id, e.code, e.message)
        except EvidenceCorrupt as e:
            if is_notification:
                return None
            return self._error(req_id, ERROR_DECLARED_MISMATCH, str(e))
        except json.JSONDecodeError as e:
            return self._error(req_id, ERROR_PARSE, f"parse error: {e}")
        except (KeyError, TypeError, ValueError) as e:
            logger.info("bad request from %s: %s", peer, e)
            return self._error(req_id, ERROR_REQUEST, f"invalid request: {e}")
        except Exception as e:  # noqa: BLE001 - JSON-RPC must answer, never drop the connection
            logger.exception("internal error handling %s from %s", raw[:80], peer)
            return self._error(req_id, ERROR_INTERNAL, f"internal error: {e}")

    @staticmethod
    def _error(req_id, code, message):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


class _ThreadingUnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


# HTTP plane (cowork factory_ring live mode, fusion-cowork#916): a
# loopback-only supplement to the UDS surface exposing the one method the
# factory nodes need, `POST /v1/evidence/append`. Same shared secret as the
# UDS surface, carried as `Authorization: Bearer <token>`. Loopback bind is
# hard-coded — the plane carries write authority to the tamper-evident
# journal and must never leave the host. Reply adds `chain_hash` (alias of
# the UDS `hash` field) to match the contract the factory node parses.
_HTTP_STATUS = {
    ERROR_PARSE: 400,
    ERROR_REQUEST: 400,
    ERROR_METHOD: 404,
    ERROR_UNAUTHORIZED: 401,
    ERROR_PAUSED: 409,
    ERROR_DECLARED_MISMATCH: 409,
    ERROR_INTERNAL: 500,
}
_HTTP_BODY_LIMIT = 1 << 20  # 1 MiB


class EvidenceHTTPHandler(http.server.BaseHTTPRequestHandler):
    service = None  # injected by serve()

    def do_POST(self):
        if self.path != "/v1/evidence/append":
            self._reply(404, {"error": "not found"})
            return
        auth = self.headers.get("Authorization", "")
        token = auth[len("Bearer ") :] if auth.startswith("Bearer ") else ""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > _HTTP_BODY_LIMIT:
            self._reply(413, {"error": "body too large or invalid length"})
            return
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("body must be a JSON object")
            # The factory node posts the stage-event shape {"kind", "facts"};
            # map it onto the evidence.append contract (source is required
            # there). An explicit "source"/"payload" wins when present.
            payload = body.get("payload")
            if payload is None:
                payload = body.get("facts") or {}
            if not isinstance(body.get("kind"), str) or not body["kind"].strip():
                raise ValueError("kind is required and must be a non-empty string")
            params = {
                "kind": body.get("kind"),
                "source": body.get("source") or "cowork-factory-ring",
                "payload": payload,
                "fact_keys": body.get("fact_keys") or {},
            }
            result = self.service.dispatch("evidence.append", params, token)
        except RPCError as e:
            self._reply(_HTTP_STATUS.get(e.code, 500), {"error": e.message})
            return
        except (json.JSONDecodeError, ValueError, TypeError) as e:
            self._reply(400, {"error": f"invalid body: {e}"})
            return
        except Exception:  # noqa: BLE001 - HTTP must answer, never hang up
            logger.exception("internal error on HTTP append")
            self._reply(500, {"error": "internal error"})
            return
        self._reply(200, {**result, "chain_hash": result.get("hash")})

    def _reply(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        logger.info("http %s", fmt % args)


class _ThreadingHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(config):
    # Blocking; removes a stale socket left by a crashed previous run.
    service = EvidenceService(config)
    socket_path = config["socket_path"]
    parent = os.path.dirname(socket_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.exists(socket_path):
        os.unlink(socket_path)
    handler = type("BoundRPCHandler", (_RPCHandler,), {"service": service})
    server = _ThreadingUnixServer(socket_path, handler)
    http_server = None
    http_port = config.get("http_port") or 0
    if http_port:
        # Loopback only, by construction: the host octet is hard-coded, the
        # config cannot move the plane off 127.0.0.1.
        bound = type("BoundHTTPHandler", (EvidenceHTTPHandler,), {"service": service})
        http_server = _ThreadingHTTPServer(("127.0.0.1", int(http_port)), bound)
        threading.Thread(target=http_server.serve_forever, daemon=True).start()
        logger.info("evidence http plane listening on 127.0.0.1:%s", http_port)
    logger.info("evidence service listening on %s", socket_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("service stopped by keyboard interrupt")
    finally:
        server.server_close()
        if http_server is not None:
            http_server.shutdown()
            http_server.server_close()
        if os.path.exists(socket_path):
            os.unlink(socket_path)
        logger.info("service socket removed")


def client_call(socket_path, token, method, params):
    # One-shot client helper: connect, send one request, read one reply,
    # close. Good enough for tests and operator scripts; Go consumers keep
    # a persistent connection and frame with newlines the same way.
    import socket

    request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "token": token}}
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(socket_path)
        sock.sendall(json.dumps(request).encode("utf-8") + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
    finally:
        sock.close()
    return json.loads(buf.decode("utf-8"))
