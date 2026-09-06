"""Private local filesystem storage for development and tests."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

from vayca_agent.domain.providers import StoredObject


class LocalFilesystemStorage:
    """Persist private bytes below one configured root directory."""

    name = "local"

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        if not key or Path(key).is_absolute():
            raise ValueError("storage key must be a relative non-empty path")
        parts = Path(key).parts
        if ".." in parts:
            raise ValueError("storage key cannot escape the storage root")
        path = (self.root / key).resolve()
        try:
            path.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("storage key cannot escape the storage root") from exc
        return path

    async def put(self, key: str, content: bytes, *, content_type: str) -> StoredObject:
        path = self._path(key)

        def write():
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)

        await asyncio.to_thread(write)
        return StoredObject(key=key, content_type=content_type, size_bytes=len(content))

    async def get(self, key: str) -> bytes | None:
        path = self._path(key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            return None


LocalStorageProvider = LocalFilesystemStorage
