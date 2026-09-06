import os
import stat

import pytest

from vayca_agent.providers import storage as module


@pytest.mark.asyncio
async def test_private_creation_and_durable_replace(tmp_path, monkeypatch):
    synced = []
    original = os.fsync

    def fsync(descriptor):
        synced.append(stat.S_ISDIR(os.fstat(descriptor).st_mode))
        original(descriptor)

    monkeypatch.setattr(module.os, "fsync", fsync)
    root = tmp_path / "new" / "private"
    storage = module.LocalFilesystemStorage(root)
    await storage.put("tenant/message/ticket.txt", b"first", content_type="text/plain")
    for directory in (tmp_path / "new", root, root / "tenant", root / "tenant/message"):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((root / "tenant/message/ticket.txt").stat().st_mode) == 0o600
    assert synced[-2:] == [False, True]  # File bytes, then the renamed directory entry.
    await storage.put("tenant/message/ticket.txt", b"second", content_type="text/plain")
    assert await module.LocalFilesystemStorage(root).get("tenant/message/ticket.txt") == b"second"
    assert list((root / "tenant/message").iterdir()) == [root / "tenant/message/ticket.txt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["file", "directory"])
async def test_failed_sync_is_not_acknowledged_and_retry_recovers(tmp_path, monkeypatch, failure):
    storage = module.LocalFilesystemStorage(tmp_path)
    await storage.put("ticket.txt", b"original", content_type="text/plain")

    def fail(_):
        raise OSError("synthetic directory sync failure")

    with monkeypatch.context() as patch:
        if failure == "directory":
            patch.setattr(module, "_sync_directory", fail)
        else:
            patch.setattr(module.os, "fsync", fail)
        with pytest.raises(OSError):
            await storage.put("ticket.txt", b"replacement", content_type="text/plain")
    if failure == "file":
        assert await storage.get("ticket.txt") == b"original"
    # The replace may have succeeded before sync failed. A same-key retry is safe.
    await storage.put("ticket.txt", b"replacement", content_type="text/plain")
    assert await storage.get("ticket.txt") == b"replacement"
    assert list(tmp_path.iterdir()) == [tmp_path / "ticket.txt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [".", "./", "", "../outside"])
async def test_invalid_object_keys_never_write_outside_storage(tmp_path, key):
    root = tmp_path / "private"
    storage = module.LocalFilesystemStorage(root)
    with pytest.raises(ValueError):
        await storage.put(key, b"private bytes", content_type="text/plain")
    assert list(tmp_path.iterdir()) == [root]
    assert list(root.iterdir()) == []
