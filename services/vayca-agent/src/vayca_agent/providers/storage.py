"""Private local filesystem storage for development and tests."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path, PurePosixPath
from uuid import uuid4

from vayca_agent.domain.providers import StoredObject


class LocalFilesystemStorage:
    """Persist private bytes below one configured root directory."""

    name = "local"

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        _ensure_directory(self.root)

    def _path(self, key: str) -> Path:
        if not key or Path(key).is_absolute():
            raise ValueError("storage key must be a relative non-empty path")
        parts = Path(key).parts
        if ".." in parts:
            raise ValueError("storage key cannot escape the storage root")
        path = (self.root / key).resolve()
        if path == self.root:
            raise ValueError("storage key must name an object below the storage root")
        try:
            path.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("storage key cannot escape the storage root") from exc
        return path

    async def put(self, key: str, content: bytes, *, content_type: str) -> StoredObject:
        path = self._path(key)

        def write():
            _ensure_directory(path.parent)
            descriptor, temporary = tempfile.mkstemp(dir=path.parent)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
                _sync_directory(path.parent)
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


class GoogleCloudStorage:
    """Private durable media; credentials come from the Cloud Run service identity."""

    name = "gcs"

    def __init__(self, bucket: str, *, client=None) -> None:
        if not bucket or "/" in bucket:
            raise ValueError("GCS_BUCKET must be a bucket name")
        if client is None:
            from google.cloud import storage

            client = storage.Client()
        self.bucket = client.bucket(bucket)

    def _blob(self, key: str):
        path = PurePosixPath(key)
        if not key or path.is_absolute() or ".." in path.parts or str(path) != key or key == ".":
            raise ValueError("storage key must be a canonical relative object path")
        return self.bucket.blob(key)

    async def put(self, key: str, content: bytes, *, content_type: str) -> StoredObject:
        await asyncio.to_thread(
            self._blob(key).upload_from_string,
            content,
            content_type=content_type,
            timeout=20,
        )
        return StoredObject(key=key, content_type=content_type, size_bytes=len(content))

    async def get(self, key: str) -> bytes | None:
        from google.api_core.exceptions import NotFound

        try:
            return await asyncio.to_thread(self._blob(key).download_as_bytes, timeout=20)
        except NotFound:
            return None

    def probe(self) -> None:
        # A unique sentinel cannot overwrite trip media or race with another probe.
        blob = self._blob(f"_health/{uuid4()}")
        try:
            blob.upload_from_string(b"vayca-readiness", timeout=2, retry=None)
            if blob.download_as_bytes(timeout=2, retry=None) != b"vayca-readiness":
                raise OSError("storage round trip failed")
        finally:
            from google.api_core.exceptions import NotFound

            try:
                blob.delete(timeout=2, retry=None)
            except NotFound:
                pass


def _ensure_directory(path: Path) -> None:
    if path.is_dir():
        return
    _ensure_directory(path.parent)
    path.mkdir(mode=0o700, exist_ok=True)
    _sync_directory(path.parent)


def _sync_directory(path: Path) -> None:
    """Persist directory entries as well as bytes before acknowledging capture."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
