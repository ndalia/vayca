from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound

from vayca_agent.providers.storage import GoogleCloudStorage


@pytest.mark.asyncio
async def test_gcs_round_trip_missing_object_and_failures():
    client = MagicMock()
    blob = client.bucket.return_value.blob.return_value
    storage = GoogleCloudStorage("private-test", client=client)
    stored = await storage.put("tenant/message/photo.jpg", b"photo", content_type="image/jpeg")
    assert stored.size_bytes == 5
    blob.upload_from_string.assert_called_once_with(b"photo", content_type="image/jpeg", timeout=20)
    blob.download_as_bytes.return_value = b"photo"
    assert await storage.get(stored.key) == b"photo"
    blob.download_as_bytes.side_effect = NotFound("missing")
    assert await storage.get(stored.key) is None
    blob.download_as_bytes.side_effect = PermissionError("private")
    with pytest.raises(PermissionError):
        await storage.get(stored.key)
    for key in ("", "/absolute", "../escape", "a/../escape", ".", "a//b", "a/"):
        with pytest.raises(ValueError):
            await storage.get(key)


def test_probe_uses_unique_sentinel_and_cleans_up_on_failure():
    client = MagicMock()
    storage = GoogleCloudStorage("private-test", client=client)
    blob = client.bucket.return_value.blob.return_value
    blob.download_as_bytes.return_value = b"corrupt"
    with pytest.raises(OSError):
        storage.probe()
    assert client.bucket.return_value.blob.call_args.args[0].startswith("_health/")
    blob.delete.assert_called_once_with(timeout=2, retry=None)
