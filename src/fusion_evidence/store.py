# Content-addressed immutable evidence store. Publication protocol (no
# step ever overwrites existing evidence): exclusive temp file, write, fsync,
# hardlink to the digest path (fails if it already exists), unlink the temp
# name, fsync the parent directory, then record the reference. A crash at any
# point leaves either an orphan (cleaned by recovery after the grace period)
# or nothing. Recovery also completes interrupted purges and removes stale
# temp files immediately.
#
# Blob contract (factory-ai consumer, P1 settlement): publications may carry
# a tenant scope, declared sha256/length (fail-visible on mismatch), and
# legal-hold references. A held object is never purgeable. Recovery returns
# a typed report matching the factory-ai categories: removed orphans,
# grace-kept orphans, unrecorded loss (a referenced digest whose blob file
# is gone — fail-visible for audit) and incomplete purges (cannot occur in
# the file store's single-step purge; reported as an empty list for
# contract parity with the Go implementation).

import hashlib
import json
import logging
import os
import time
import uuid

from .journal import canonical

logger = logging.getLogger(__name__)

GRACE_PERIOD = 24 * 3600
REFS_FILE = "refs.json"


class StoreError(Exception):
    pass


class EvidenceCorrupt(StoreError):
    pass


class RecoveryReport:
    # Typed recovery outcome. incomplete_purge stays in the contract for
    # parity with the Go store; the file store's purge is a single unlink
    # after the grace check, so the category is always empty here.

    def __init__(self, removed_orphans=None, grace_kept=None, unrecorded_loss=None):
        self.removed_orphans = removed_orphans or []
        self.grace_kept = grace_kept or []
        self.unrecorded_loss = unrecorded_loss or []
        self.incomplete_purge = []

    @property
    def removed(self):
        # Backward-compatible flat view: orphans + stale temp names.
        return self.removed_orphans

    def to_dict(self):
        return {
            "removed_orphans": self.removed_orphans,
            "grace_kept": self.grace_kept,
            "unrecorded_loss": self.unrecorded_loss,
            "incomplete_purge": self.incomplete_purge,
        }


class Store:
    def __init__(self, root):
        self.root = str(root)
        os.makedirs(self.root, exist_ok=True)

    def _refs_path(self):
        return os.path.join(self.root, REFS_FILE)

    def _refs(self):
        if not os.path.exists(self._refs_path()):
            return {}
        with open(self._refs_path(), "r", encoding="utf-8") as f:
            return json.load(f)

    def _save_refs(self, refs):
        path = self._refs_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(canonical(refs) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        self._fsync_dir(self.root)

    def _fsync_dir(self, path):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _path_for(self, digest):
        return os.path.join(self.root, digest[:2], digest)

    def publish(self, data):
        digest = hashlib.sha256(data).hexdigest()
        final = self._path_for(digest)
        if os.path.exists(final):
            # Idempotent: existing content must match its address exactly.
            self.read(digest)
            logger.info("publish no-op, digest %s already present", digest)
            return digest
        shard = os.path.dirname(final)
        os.makedirs(shard, exist_ok=True)
        tmp = os.path.join(self.root, f"tmp-{os.getpid()}-{uuid.uuid4().hex}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, final)  # atomic no-overwrite: fails if final exists
        except FileExistsError:
            os.unlink(tmp)
            self.read(digest)
            logger.info("publish raced with concurrent publish, digest %s kept", digest)
            return digest
        os.unlink(tmp)
        self._fsync_dir(shard)
        logger.info("published digest=%s bytes=%s", digest, len(data))
        return digest

    def read(self, digest):
        path = self._path_for(digest)
        if not os.path.exists(path):
            raise StoreError(f"digest {digest} not found")
        with open(path, "rb") as f:
            data = f.read()
        actual = hashlib.sha256(data).hexdigest()
        if actual != digest:
            raise EvidenceCorrupt(f"digest {digest} content hash mismatch: {actual}")
        return data

    def add_ref(self, digest, meta=None):
        refs = self._refs()
        entry = {"added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if meta:
            entry["meta"] = meta
        refs[digest] = entry
        self._save_refs(refs)
        logger.info("ref added digest=%s meta=%s", digest, meta)

    def publish_blob(
        self, data, tenant_id, expected_sha256=None, expected_length=None, hold_refs=None, meta=None
    ):
        # factory-ai blob contract: fail visibly on a declared-hash or
        # declared-length mismatch BEFORE anything is written, then publish
        # and record the tenant-scoped reference with legal holds.
        digest = hashlib.sha256(data).hexdigest()
        if expected_sha256 is not None and expected_sha256 != digest:
            msg = f"declared sha256 mismatch: expected {expected_sha256}, got {digest}"
            raise EvidenceCorrupt(msg + "; nothing published")
        if expected_length is not None and expected_length != len(data):
            msg = f"declared length mismatch: expected {expected_length}, got {len(data)}"
            raise EvidenceCorrupt(msg + "; nothing published")
        self.publish(data)
        refs = self._refs()
        entry = refs.get(digest)
        if entry is None or "records" not in entry:
            legacy = dict(entry) if entry else {}
            entry = {"records": [], "added_at": legacy.get("added_at")}
            if legacy.get("meta"):
                entry["meta"] = legacy["meta"]
            refs[digest] = entry
        entry["records"].append(
            {
                "tenant_id": tenant_id,
                "hold_refs": list(hold_refs or []),
                "added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "meta": meta or {},
            }
        )
        self._save_refs(refs)
        logger.info(
            "blob published digest=%s tenant=%s holds=%s bytes=%s",
            digest,
            tenant_id,
            hold_refs or [],
            len(data),
        )
        return digest

    def _records(self, refs, digest):
        entry = refs.get(digest) or {}
        if "records" in entry:
            return entry["records"]
        return [entry] if entry else []

    def _holds(self, refs, digest):
        return [h for r in self._records(refs, digest) for h in (r.get("hold_refs") or [])]

    def add_hold(self, digest, hold_id, tenant_id=None):
        # Legal hold added after publication; held objects are never
        # purgeable by recovery.
        refs = self._refs()
        if digest not in refs:
            raise StoreError(f"digest {digest} not referenced, cannot hold")
        records = self._records(refs, digest)
        target = None
        for r in records:
            if r.get("tenant_id") == tenant_id:
                target = r
                break
        if target is None:
            target = records[0] if records else None
        if target is None:
            raise StoreError(f"digest {digest} has no records")
        holds = target.setdefault("hold_refs", [])
        if hold_id not in holds:
            holds.append(hold_id)
        self._save_refs(refs)
        logger.info("hold added digest=%s hold=%s tenant=%s", digest, hold_id, tenant_id)

    def release_hold(self, digest, hold_id, tenant_id=None):
        refs = self._refs()
        if digest not in refs:
            raise StoreError(f"digest {digest} not referenced, cannot release hold")
        for r in self._records(refs, digest):
            if tenant_id is not None and r.get("tenant_id") != tenant_id:
                continue
            holds = r.get("hold_refs") or []
            if hold_id in holds:
                holds.remove(hold_id)
        self._save_refs(refs)
        logger.info("hold released digest=%s hold=%s tenant=%s", digest, hold_id, tenant_id)

    def refs(self):
        return self._refs()

    def recover(self, now=None):
        # Remove stale temp files immediately (interrupted publishes), then
        # remove unreferenced, unheld content older than the grace period.
        # Referenced and young orphans survive; crashes between publish and
        # add_ref self-heal inside the window. A referenced digest whose
        # blob file is gone is unrecorded loss and never touches the
        # orphans: it is reported fail-visible for audit.
        now = now if now is not None else time.time()
        refs = self._refs()
        report = RecoveryReport()
        for name in os.listdir(self.root):
            if name.startswith("tmp-"):
                os.unlink(os.path.join(self.root, name))
                report.removed_orphans.append(name)
        for shard in sorted(os.listdir(self.root)):
            if len(shard) != 2 or not os.path.isdir(os.path.join(self.root, shard)):
                continue
            shard_dir = os.path.join(self.root, shard)
            for name in sorted(os.listdir(shard_dir)):
                path = os.path.join(shard_dir, name)
                if name in refs or self._holds(refs, name):
                    continue
                age = now - os.path.getmtime(path)
                if age > GRACE_PERIOD:
                    os.unlink(path)
                    report.removed_orphans.append(f"{shard}/{name}")
                    logger.info("recovery removed orphan %s (age %.0fs)", name, age)
                else:
                    report.grace_kept.append(f"{shard}/{name}")
            if not os.listdir(shard_dir):
                os.rmdir(shard_dir)
        for digest in refs:
            if not os.path.exists(self._path_for(digest)):
                report.unrecorded_loss.append(digest)
                logger.error("unrecorded loss: referenced digest %s has no blob file", digest)
        if report.removed_orphans:
            self._fsync_dir(self.root)
        logger.info(
            "recovery complete: removed=%s grace_kept=%s unrecorded_loss=%s",
            report.removed_orphans,
            report.grace_kept,
            report.unrecorded_loss,
        )
        return report
