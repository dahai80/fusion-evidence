# Content-addressed immutable evidence store. Publication protocol (no
# step ever overwrites existing evidence): exclusive temp file, write, fsync,
# hardlink to the digest path (fails if it already exists), unlink the temp
# name, fsync the parent directory, then record the reference. A crash at any
# point leaves either an orphan (cleaned by recovery after the grace period)
# or nothing. Recovery also completes interrupted purges and removes stale
# temp files immediately.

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

    def refs(self):
        return self._refs()

    def recover(self, now=None):
        # Remove stale temp files immediately (interrupted publishes), then
        # remove unreferenced content older than the grace period. Referenced
        # and young orphans survive; crashes between publish and add_ref
        # self-heal inside the window.
        now = now if now is not None else time.time()
        refs = self._refs()
        removed = []
        for name in os.listdir(self.root):
            if name.startswith("tmp-"):
                os.unlink(os.path.join(self.root, name))
                removed.append(name)
        for shard in sorted(os.listdir(self.root)):
            if len(shard) != 2 or not os.path.isdir(os.path.join(self.root, shard)):
                continue
            shard_dir = os.path.join(self.root, shard)
            for name in sorted(os.listdir(shard_dir)):
                path = os.path.join(shard_dir, name)
                if name in refs:
                    continue
                age = now - os.path.getmtime(path)
                if age > GRACE_PERIOD:
                    os.unlink(path)
                    removed.append(f"{shard}/{name}")
                    logger.info("recovery removed orphan %s (age %.0fs)", name, age)
            if not os.listdir(shard_dir):
                os.rmdir(shard_dir)
        if removed:
            self._fsync_dir(self.root)
        logger.info("recovery complete, removed=%s", removed)
        return removed
