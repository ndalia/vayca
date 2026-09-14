"""Real stdio MCP client for one isolated VAYCA Lab environment."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from .environment import ALLOWED_TOOLS, initialize_database
from .models import Scenario
from .trace import TraceRecorder, json_safe


class LabEnvironmentError(RuntimeError):
    """The controlled environment could not enforce its contract."""


@dataclass(frozen=True, slots=True)
class ToolObservation:
    event_id: str
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any] | None
    error: str | None
    duration_ms: int

    @property
    def succeeded(self) -> bool:
        return self.error is None and self.result is not None


def _tool_value(result: Any) -> dict[str, Any] | None:
    structured = getattr(result, "structuredContent", None)
    if structured is None:
        structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        value = structured.get("result") if set(structured) == {"result"} else structured
        if isinstance(value, dict):
            return json_safe(value)
    values: list[Any] = []
    for content in getattr(result, "content", []) or []:
        if isinstance(content, TextContent):
            try:
                values.append(json.loads(content.text))
            except (TypeError, ValueError):
                values.append(content.text)
    if len(values) == 1 and isinstance(values[0], dict):
        return json_safe(values[0])
    if values:
        return {"content": json_safe(values)}
    return None


class IsolatedMcpEnvironment:
    """Create, connect to, and destroy one run-scoped MCP server/database."""

    def __init__(
        self,
        scenario: Scenario,
        *,
        run_id: str,
        trace: TraceRecorder,
        timeout_seconds: float = 10.0,
        max_tool_calls: int = 20,
    ) -> None:
        self.scenario = scenario
        self.run_id = run_id
        self.trace = trace
        self.timeout_seconds = timeout_seconds
        self.max_tool_calls = max_tool_calls
        self.tool_call_count = 0
        self._tempdir: TemporaryDirectory[str] | None = None
        self._stack: AsyncExitStack | None = None
        self.session: ClientSession | None = None
        self.database_path: Path | None = None
        self.tool_schemas: dict[str, dict[str, Any]] = {}

    async def __aenter__(self) -> IsolatedMcpEnvironment:
        self._tempdir = TemporaryDirectory(prefix=f"vayca-lab-{self.run_id[:8]}-")
        try:
            self.database_path = Path(self._tempdir.name) / "environment.sqlite"
            initialize_database(self.scenario, self.database_path, run_id=self.run_id)
            source_root = Path(__file__).resolve().parents[2]
            params = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-m",
                    "vayca_agent.lab.environment",
                    "--db",
                    str(self.database_path),
                    "--trip-id",
                    self.scenario.trip.trip_id,
                ],
                # Do not pass the application environment or credentials to the lab server.
                env={"PYTHONPATH": str(source_root)},
            )
            self._stack = AsyncExitStack()
            read, write = await self._stack.enter_async_context(stdio_client(params))
            self.session = await self._stack.enter_async_context(ClientSession(read, write))
            await asyncio.wait_for(self.session.initialize(), timeout=self.timeout_seconds)
            response = await asyncio.wait_for(
                self.session.list_tools(), timeout=self.timeout_seconds
            )
            self.tool_schemas = {
                tool.name: json_safe(tool.model_dump(mode="json", by_alias=True))
                for tool in response.tools
            }
            self.trace.record(
                "mcp.discovery",
                server="VAYCA Lab Travel Environment",
                tools=list(self.tool_schemas.values()),
            )
            if set(self.tool_schemas) != set(ALLOWED_TOOLS):
                raise LabEnvironmentError(
                    "MCP tool allowlist mismatch: "
                    f"expected {sorted(ALLOWED_TOOLS)}, got {sorted(self.tool_schemas)}"
                )
            return self
        except BaseException:
            await self.__aexit__(None, None, None)
            raise

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolObservation:
        if self.session is None:
            raise LabEnvironmentError("MCP environment is not connected")
        if name not in ALLOWED_TOOLS:
            event_id = self.trace.record(
                "tool.call.rejected", tool_name=name, arguments=arguments, reason="not_allowlisted"
            )
            return ToolObservation(event_id, name, arguments, None, "tool is not allowlisted", 0)
        if self.tool_call_count >= self.max_tool_calls:
            raise LabEnvironmentError("maximum MCP tool-call limit exceeded")
        self.tool_call_count += 1
        started = monotonic()
        result: dict[str, Any] | None = None
        error: str | None = None
        try:
            response = await asyncio.wait_for(
                self.session.call_tool(
                    name,
                    arguments=arguments,
                    read_timeout_seconds=timedelta(seconds=self.timeout_seconds),
                ),
                timeout=self.timeout_seconds,
            )
            result = _tool_value(response)
            if bool(getattr(response, "isError", False)):
                error = json.dumps(
                    result or {"error": "MCP tool returned an error"}, sort_keys=True
                )
        except Exception as exc:  # the trace must retain protocol and validation failures
            error = f"{type(exc).__name__}: {exc}"
        duration_ms = round((monotonic() - started) * 1000)
        event_id = self.trace.record(
            "tool.call",
            tool_name=name,
            arguments=arguments,
            result=result,
            error=error,
            duration_ms=duration_ms,
        )
        return ToolObservation(event_id, name, arguments, result, error, duration_ms)

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._stack is not None:
            await self._stack.aclose()
        if self._tempdir is not None:
            self._tempdir.cleanup()
        self.trace.record("mcp.closed", database_removed=True)


__all__ = ["IsolatedMcpEnvironment", "LabEnvironmentError", "ToolObservation"]
