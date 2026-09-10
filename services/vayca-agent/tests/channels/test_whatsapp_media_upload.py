import httpx
import pytest

from vayca_agent.channels.whatsapp import WhatsAppChannelAdapter


@pytest.mark.asyncio
async def test_whatsapp_upload_media_returns_provider_id_without_public_url():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"id": "media-card-1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="token",
            phone_number_id="123",
            app_secret="secret",
            verify_token="verify",
            client=client,
        )
        media_id = await adapter.upload_media(
            b"private-card-bytes",
            filename="../vayca-card.png",
            content_type="image/png",
        )

    assert media_id == "media-card-1"
    assert requests[0].url.path == "/v21.0/123/media"
    assert requests[0].headers["authorization"] == "Bearer token"
    assert b"vayca-card.png" in requests[0].content
    assert b"private-card-bytes" in requests[0].content


@pytest.mark.asyncio
async def test_whatsapp_upload_media_rejects_non_images_and_empty_bytes():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: None)) as client:
        adapter = WhatsAppChannelAdapter(
            access_token="token",
            phone_number_id="123",
            app_secret="secret",
            verify_token="verify",
            client=client,
        )
        with pytest.raises(ValueError, match="images"):
            await adapter.upload_media(b"bytes", content_type="text/plain")
        with pytest.raises(ValueError, match="between 1 byte"):
            await adapter.upload_media(b"", content_type="image/png")
