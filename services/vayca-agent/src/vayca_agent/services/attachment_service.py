"""Evidence-bound attachment extraction seams."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import mimetypes
import socket
from base64 import b64encode
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any, Protocol
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.providers.base import StorageProvider


class AttachmentExtractionError(RuntimeError):
    """Base error for an attachment that cannot be converted to evidence."""


class MissingEvidenceError(AttachmentExtractionError):
    """Raised when content or a required extraction seam is unavailable."""


class UnsupportedAttachmentError(AttachmentExtractionError):
    """Raised when no safe extractor supports an attachment type."""


class TextExtractionModel(Protocol):
    async def extract_text(
        self,
        content: bytes,
        *,
        filename: str,
        content_type: str,
    ) -> str: ...


class VisionExtractionModel(Protocol):
    async def extract_text(
        self,
        content: bytes,
        *,
        filename: str,
        content_type: str,
    ) -> str: ...


@dataclass(frozen=True, slots=True)
class AttachmentEvidence:
    """Verbatim or model-extracted text tied to one source attachment."""

    filename: str
    content_type: str
    text: str
    source: str
    extracted_by: str
    content: bytes = field(repr=False, default=b"")


class AttachmentService:
    """Resolve private bytes and expose only explicitly extracted evidence."""

    def __init__(
        self,
        *,
        storage: StorageProvider | None = None,
        text_model: TextExtractionModel | Any | None = None,
        vision_model: VisionExtractionModel | Any | None = None,
        vision_fallback_model: VisionExtractionModel | Any | None = None,
        pdf_text_model: TextExtractionModel | Any | None = None,
        http_client: httpx.AsyncClient | None = None,
        max_download_bytes: int = 10 * 1024 * 1024,
        allowed_download_hosts: set[str] | frozenset[str] | None = None,
    ) -> None:
        self.storage = storage
        self.text_model = text_model
        self.vision_model = vision_model
        self.vision_fallback_model = vision_fallback_model
        self.pdf_text_model = pdf_text_model
        self._http_client = http_client or httpx.AsyncClient(timeout=20)
        self._owns_http_client = http_client is None
        self.max_download_bytes = max_download_bytes
        self.allowed_download_hosts = (
            frozenset(host.casefold().rstrip(".") for host in allowed_download_hosts)
            if allowed_download_hosts is not None
            else None
        )

    async def capture(
        self,
        attachment: MessageAttachment,
        *,
        storage_key: str,
        content: bytes | None = None,
    ) -> MessageAttachment:
        """Download one authenticated-provider attachment into private storage."""

        if attachment.storage_key:
            raise UnsupportedAttachmentError("external storage keys are not accepted")
        if self.storage is None:
            raise MissingEvidenceError("attachment storage is unavailable")
        if attachment.size_bytes and attachment.size_bytes > self.max_download_bytes:
            raise UnsupportedAttachmentError("attachment exceeds the 10 MB limit")
        response_type = ""
        if content is None:
            if not attachment.url:
                raise MissingEvidenceError("attachment content or URL is unavailable")
            parsed = urlparse(attachment.url)
            if parsed.scheme != "https" or not parsed.hostname:
                raise UnsupportedAttachmentError("attachment URL must use HTTPS")
            hostname = parsed.hostname.casefold().rstrip(".")
            if (
                self.allowed_download_hosts is not None
                and hostname not in self.allowed_download_hosts
            ):
                raise UnsupportedAttachmentError("attachment host is not allowlisted")
            try:
                address = ipaddress.ip_address(parsed.hostname)
            except ValueError:
                address = None
            if address is not None:
                addresses = [address]
            else:
                try:
                    resolved = await asyncio.to_thread(
                        socket.getaddrinfo,
                        hostname,
                        parsed.port or 443,
                        type=socket.SOCK_STREAM,
                    )
                except OSError as exc:
                    raise UnsupportedAttachmentError(
                        "attachment URL hostname cannot be resolved"
                    ) from exc
                addresses = [ipaddress.ip_address(item[4][0]) for item in resolved]
            if not addresses or any(not item.is_global for item in addresses):
                raise UnsupportedAttachmentError("attachment URL cannot target a private address")

            downloaded = bytearray()
            async with self._http_client.stream(
                "GET", attachment.url, follow_redirects=False
            ) as response:
                response.raise_for_status()
                declared = int(response.headers.get("content-length", "0") or 0)
                if declared > self.max_download_bytes:
                    raise UnsupportedAttachmentError("attachment exceeds the 10 MB limit")
                async for chunk in response.aiter_bytes():
                    downloaded.extend(chunk)
                    if len(downloaded) > self.max_download_bytes:
                        raise UnsupportedAttachmentError("attachment exceeds the 10 MB limit")
                response_type = response.headers.get("content-type", "").partition(";")[0].lower()
            content = bytes(downloaded)
        if len(content) > self.max_download_bytes:
            raise UnsupportedAttachmentError("attachment exceeds the 10 MB limit")

        safe_name = PurePath(attachment.filename).name or "attachment"
        content_type = response_type or attachment.content_type
        if content_type == "application/octet-stream":
            content_type = mimetypes.guess_type(safe_name)[0] or content_type
        if not _is_supported_attachment(safe_name, content_type):
            raise UnsupportedAttachmentError("attachment type is not supported")
        await self.storage.put(storage_key, content, content_type=content_type)
        return MessageAttachment(
            attachment_id=uuid4(),
            filename=safe_name,
            content_type=content_type,
            external_id=attachment.external_id,
            storage_key=storage_key,
            size_bytes=len(content),
        )

    async def extract(
        self,
        attachment: MessageAttachment | Mapping[str, Any] | str,
        content: bytes | str | None = None,
    ) -> AttachmentEvidence:
        """Extract evidence, failing closed when a seam is not configured."""

        if isinstance(attachment, str):
            filename = "inline.txt"
            content_type = "text/plain"
            source = "inline"
        else:
            value = attachment
            filename = str(_value(value, "filename", "attachment"))
            content_type = str(_value(value, "content_type", "application/octet-stream")).lower()
            source = str(
                _value(value, "storage_key", None) or _value(value, "url", None) or filename
            )

        payload = await self._content(attachment, content)
        if content_type.startswith("text/") or _is_text_extension(filename, content_type):
            text = _decode_text(payload)
            return self._evidence(filename, content_type, text, source, "utf8", payload)

        if content_type == "application/pdf" or filename.lower().endswith(".pdf"):
            model = self.pdf_text_model or self.text_model
            if model is None:
                raise UnsupportedAttachmentError(
                    f"PDF text extraction is not configured for {filename}"
                )
            text = await _call_extractor(model, payload, filename, content_type)
            return self._evidence(filename, content_type, text, source, "pdf-text-model", payload)

        if content_type.startswith("image/") or _is_image_extension(filename):
            if self.vision_model is None:
                raise MissingEvidenceError(
                    f"vision extraction is required for image attachment {filename}"
                )
            try:
                text = await _call_extractor(self.vision_model, payload, filename, content_type)
                extracted_by = "vision-model"
            except Exception:
                if self.vision_fallback_model is None:
                    raise
                text = await _call_extractor(
                    self.vision_fallback_model, payload, filename, content_type
                )
                extracted_by = "vision-fallback-model"
            return self._evidence(filename, content_type, text, source, extracted_by, payload)

        if self.text_model is not None:
            text = await _call_extractor(self.text_model, payload, filename, content_type)
            return self._evidence(filename, content_type, text, source, "text-model", payload)
        raise UnsupportedAttachmentError(
            f"no safe extractor is configured for {content_type} attachment {filename}"
        )

    extract_evidence = extract
    extract_text = extract

    async def aclose(self) -> None:
        if self._owns_http_client:
            await self._http_client.aclose()

    async def _content(
        self,
        attachment: MessageAttachment | Mapping[str, Any] | str,
        content: bytes | str | None,
    ) -> bytes:
        if content is not None:
            return content.encode() if isinstance(content, str) else content
        storage_key = None if isinstance(attachment, str) else _value(attachment, "storage_key")
        if storage_key and self.storage is not None:
            stored = await self.storage.get(str(storage_key))
            if stored is not None:
                return stored
        raise MissingEvidenceError("attachment content is unavailable")

    @staticmethod
    def _evidence(
        filename: str,
        content_type: str,
        text: str,
        source: str,
        extracted_by: str,
        content: bytes,
    ) -> AttachmentEvidence:
        if not isinstance(text, str) or not text.strip():
            raise MissingEvidenceError(f"no extractable text was returned for {filename}")
        return AttachmentEvidence(
            filename=filename,
            content_type=content_type,
            text=text,
            source=source,
            extracted_by=extracted_by,
            content=content,
        )


async def _call_extractor(
    model: Any,
    content: bytes,
    filename: str,
    content_type: str,
) -> str:
    method = getattr(model, "extract_text", None) or getattr(model, "extract", None)
    if method is None:
        method = getattr(model, "ainvoke", None)
        if method is None:
            raise TypeError("configured extraction seam must expose extract_text or extract")
        media_type = _image_content_type(filename, content_type)
        encoded = b64encode(content).decode("ascii")
        result = method(
            [
                (
                    "system",
                    "Transcribe all visible travel-document text exactly. "
                    "Do not infer missing values.",
                ),
                (
                    "human",
                    [
                        {"type": "text", "text": f"Transcribe {filename}."},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{media_type};base64,{encoded}"},
                        },
                    ],
                ),
            ]
        )
        if inspect.isawaitable(result):
            result = await result
        result = getattr(result, "content", result)
        if isinstance(result, list):
            result = "\n".join(
                str(block.get("text", ""))
                for block in result
                if isinstance(block, Mapping) and block.get("text")
            )
        if not isinstance(result, str):
            raise MissingEvidenceError(f"extractor returned no text for {filename}")
        return result
    try:
        result = method(content, filename=filename, content_type=content_type)
    except TypeError:
        # Tiny test fakes commonly accept only the bytes or text argument.
        result = method(content)
    if inspect.isawaitable(result):
        result = await result
    if isinstance(result, Mapping):
        result = result.get("text") or result.get("content") or result.get("transcript")
    if not isinstance(result, str):
        raise MissingEvidenceError(f"extractor returned no text for {filename}")
    return result


def _value(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _decode_text(content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MissingEvidenceError("text attachment is not valid UTF-8") from exc


def _is_text_extension(filename: str, content_type: str) -> bool:
    return content_type in {
        "application/json",
        "application/csv",
        "text/csv",
        "text/calendar",
        "application/ics",
    } or filename.lower().endswith((".txt", ".csv", ".json", ".ics", ".xml"))


def _is_image_extension(filename: str) -> bool:
    return filename.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif"))


def _is_supported_attachment(filename: str, content_type: str) -> bool:
    return (
        content_type.startswith(("image/", "text/"))
        or content_type in {"application/pdf", "application/json"}
        or filename.lower().endswith(
            (
                ".csv",
                ".doc",
                ".docx",
                ".epub",
                ".ics",
                ".odp",
                ".ods",
                ".odt",
                ".pdf",
                ".ppt",
                ".pptx",
                ".rtf",
                ".xls",
                ".xlsx",
            )
        )
    )


def _image_content_type(filename: str, content_type: str) -> str:
    if content_type.startswith("image/"):
        return content_type
    extension = PurePath(filename).suffix.lower()
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".heic": "image/heic",
    }.get(extension, content_type)


__all__ = [
    "AttachmentEvidence",
    "AttachmentExtractionError",
    "AttachmentService",
    "MissingEvidenceError",
    "TextExtractionModel",
    "UnsupportedAttachmentError",
    "VisionExtractionModel",
]
