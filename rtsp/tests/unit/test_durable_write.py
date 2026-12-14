import os

import pytest

from streaming import durable_write


def test_the_content_is_flushed_to_disk_before_it_replaces_the_file(tmp_path, monkeypatch):
    events = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(durable_write.os, "fsync", lambda descriptor: (events.append("fsync"), real_fsync(descriptor)))
    monkeypatch.setattr(durable_write.os, "replace", lambda source, target: (events.append("replace"), real_replace(source, target)))

    durable_write.write_file_durably(tmp_path / "state" / "file.bin", b"content")

    assert (tmp_path / "state" / "file.bin").read_bytes() == b"content"
    assert events[:2] == ["fsync", "replace"]
    assert events[2:] == ([] if os.name == "nt" else ["fsync"])


def test_a_failed_write_keeps_the_old_file_and_leaves_nothing_behind(tmp_path, monkeypatch):
    destination = tmp_path / "file.bin"
    destination.write_bytes(b"old")

    def failing_fsync(descriptor):
        raise OSError("disk full")

    monkeypatch.setattr(durable_write.os, "fsync", failing_fsync)

    with pytest.raises(OSError):
        durable_write.write_file_durably(destination, b"new")

    assert destination.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [destination]
