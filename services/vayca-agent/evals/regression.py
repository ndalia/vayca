"""Portable regression cases and failure-to-case conversion."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from .framework import EvalCase


def _slug(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return value or "case"


@dataclass(frozen=True, slots=True)
class RegressionCase:
    """A production-derived eval case with source and privacy metadata."""

    case_id: str
    title: str
    tags: tuple[str, ...]
    input_state: Mapping[str, Any]
    expected: Mapping[str, Any]
    conversation: tuple[Mapping[str, Any], ...] = ()
    source_run_id: str | None = None
    severity: str = "error"
    provenance: Mapping[str, Any] = field(default_factory=dict)
    eval_version: str = "eval-v1"

    @classmethod
    def from_failure(
        cls,
        failure: Mapping[str, Any],
        *,
        title: str,
        tags: tuple[str, ...] = (),
        expected: Mapping[str, Any] | None = None,
        case_id: str | None = None,
    ) -> RegressionCase:
        source_run_id = failure.get("run_id")
        input_state = failure.get("input_state") or failure.get("context_snapshot") or {}
        stable = json.dumps(input_state, sort_keys=True, default=str)
        digest = hashlib.sha256(stable.encode()).hexdigest()[:10]
        return cls(
            case_id=case_id or f"regression.{_slug(title)}.{digest}",
            title=title,
            tags=tags,
            input_state=input_state if isinstance(input_state, Mapping) else {},
            expected=expected or {},
            source_run_id=str(source_run_id) if source_run_id else None,
            severity=str(failure.get("severity", "error")),
            provenance={
                "source": "production_failure",
                "failure_category": failure.get("category"),
                "source_run_id": str(source_run_id) if source_run_id else None,
            },
        )

    def to_eval_case(self) -> EvalCase:
        return EvalCase(
            case_id=self.case_id,
            title=self.title,
            tags=self.tags,
            input_state=self.input_state,
            expected=self.expected,
            conversation=self.conversation,
            provenance=self.provenance,
            eval_version=self.eval_version,
        )

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["tags"] = list(self.tags)
        value["conversation"] = [dict(message) for message in self.conversation]
        return value


def jsonl(cases: list[RegressionCase]) -> str:
    """Serialize regression cases for a checked-in local dataset."""

    return "\n".join(json.dumps(case.as_dict(), sort_keys=True, default=str) for case in cases) + (
        "\n" if cases else ""
    )


def load_jsonl(value: str) -> list[RegressionCase]:
    """Read only the portable case format; blank lines are ignored."""

    cases: list[RegressionCase] = []
    for line in value.splitlines():
        if line.strip():
            raw = json.loads(line)
            cases.append(
                RegressionCase(
                    case_id=str(raw["case_id"]),
                    title=str(raw["title"]),
                    tags=tuple(raw.get("tags", [])),
                    input_state=raw.get("input_state", {}),
                    expected=raw.get("expected", {}),
                    conversation=tuple(
                        message
                        for message in raw.get("conversation", [])
                        if isinstance(message, Mapping)
                    ),
                    source_run_id=raw.get("source_run_id"),
                    severity=str(raw.get("severity", "error")),
                    provenance=raw.get("provenance", {}),
                    eval_version=str(raw.get("eval_version", "eval-v1")),
                )
            )
    return cases
