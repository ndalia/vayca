"""Credential-free channel used by the local demo and tests."""

from collections.abc import Callable
from typing import Any

from vayca_agent.domain.messages import OutboundMessage, SendResult


class ConsoleChannelAdapter:
    """Keep outbound messages in memory and optionally pass them to a sink."""

    name = "console"

    def __init__(self, sink: Callable[[OutboundMessage], Any] | None = None) -> None:
        self.messages: list[OutboundMessage] = []
        self._sink = sink

    async def send(self, message: OutboundMessage) -> SendResult:
        self.messages.append(message)
        if self._sink is not None:
            self._sink(message)
        return SendResult(
            channel=message.channel,
            accepted=True,
            provider_response={"provider": self.name},
        )

    @property
    def last_message(self) -> OutboundMessage | None:
        """Return the most recent message, if one has been sent."""

        return self.messages[-1] if self.messages else None
