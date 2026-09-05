"""Local attachment text extraction for the inexpensive first pass."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import PurePath
from typing import Any

from .attachment_service import MissingEvidenceError


class RapidOCRTextModel:
    """Run the bundled PP-OCR model through ONNX Runtime on local CPU."""

    def __init__(self, *, minimum_score: float = 0.5) -> None:
        self.minimum_score = minimum_score
        self._engine: Any | None = None

    async def extract_text(
        self,
        content: bytes,
        *,
        filename: str,
        content_type: str,
    ) -> str:
        del content_type
        text = await asyncio.to_thread(self._extract, content)
        if not text:
            raise MissingEvidenceError(f"local OCR returned no text for {filename}")
        return text

    def _extract(self, content: bytes) -> str:
        if self._engine is None:
            self._engine = importlib.import_module("rapidocr").RapidOCR()
        result = self._engine(content)
        texts = tuple(getattr(result, "txts", ()) or ())
        scores = tuple(getattr(result, "scores", ()) or ())
        return "\n".join(
            str(text)
            for index, text in enumerate(texts)
            if index >= len(scores) or float(scores[index]) >= self.minimum_score
        )


class AnyDocTextModel:
    """Convert supported document bytes to Markdown entirely on this host."""

    async def extract_text(
        self,
        content: bytes,
        *,
        filename: str,
        content_type: str,
    ) -> str:
        del content_type
        try:
            suffix = PurePath(filename).suffix.lower().lstrip(".")
            format_hint = suffix if suffix in {"csv"} else None
            text = await asyncio.to_thread(
                importlib.import_module("anydoc").to_markdown_bytes,
                content,
                format_hint,
            )
        except Exception as exc:
            raise MissingEvidenceError(f"AnyDoc could not read {filename}") from exc
        if not text.strip():
            raise MissingEvidenceError(f"AnyDoc returned no text for {filename}")
        return text


__all__ = ["AnyDocTextModel", "RapidOCRTextModel"]
