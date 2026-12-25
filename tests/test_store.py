import hashlib
import os
import time

import pytest

from fusion_evidence.store import EvidenceCorrupt, Store, StoreError


def test_publish_read_roundtrip(tmp_path):
    s = Store(tmp_path / "root")
    data = b"audit evidence blob"
    digest = s.publish(data)
    assert digest == hashlib.sha256(data).hexdigest()
    assert s.read(digest) == data


def test_publish_is_idempotent_no_overwrite(tmp_path):
    s = Store(tmp_path / "root")
    data = b"same bytes"
    d1 = s.publish(data)
    path = s._path_for(d1)
    first_mtime = os.path.getmtime(path)
    d2 = s.publish(data)
    assert d1 == d2
    assert os.path.getmtime(path) == first_mtime


def test_publish_leaves_no_temp_files(tmp_path):
    s = Store(tmp_path / "root")
    s.publish(b"data")
    leftovers = [n for n in os.listdir(tmp_path / "root") if n.startswith("tmp-")]
    assert leftovers == []


def test_corrupt_detection(tmp_path):
    s = Store(tmp_path / "root")
    data = b"payload"
    digest = s.publish(data)
    path = s._path_for(digest)
    os.chmod(path, 0o644)
    with open(path, "wb") as f:
        f.write(b"tampered")
    with pytest.raises(EvidenceCorrupt):
        s.read(digest)


def test_recover_keeps_referenced_and_young_orphans(tmp_path):
    s = Store(tmp_path / "root")
    keep = s.publish(b"referenced")
    orphan_young = s.publish(b"young orphan")
    s.add_ref(keep)
    report = s.recover()
    assert report.removed_orphans == []
    assert report.grace_kept == [f"{orphan_young[:2]}/{orphan_young}"]
    assert s.read(orphan_young) == b"young orphan"


def test_recover_removes_old_orphans(tmp_path):
    s = Store(tmp_path / "root")
    keep = s.publish(b"referenced")
    orphan = s.publish(b"old orphan")
    s.add_ref(keep)
    old_path = s._path_for(orphan)
    past = time.time() - 25 * 3600
    os.utime(old_path, (past, past))
    report = s.recover()
    assert f"{orphan[:2]}/{orphan}" in report.removed_orphans
    assert s.read(keep) == b"referenced"
    with pytest.raises(StoreError):
        s.read(orphan)


def test_recover_removes_stale_temp_files(tmp_path):
    s = Store(tmp_path / "root")
    tmp_file = os.path.join(s.root, "tmp-123-abc")
    with open(tmp_file, "w") as f:
        f.write("interrupted publish")
    report = s.recover()
    assert "tmp-123-abc" in report.removed_orphans
    assert not os.path.exists(tmp_file)


def test_ref_persistence(tmp_path):
    s = Store(tmp_path / "root")
    d = s.publish(b"x")
    s.add_ref(d, meta={"run": "r1"})
    assert Store(tmp_path / "root").refs()[d]["meta"] == {"run": "r1"}
