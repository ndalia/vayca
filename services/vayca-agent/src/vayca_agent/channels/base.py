"""Small protocols shared by channel adapters."""

from collections.abc import Mapping
from typing import Protocol
from uuid import UUID

from vayca_agent.domain.messages import IncomingEnvelope, OutboundMessage, SendResult


class ChannelAdapter(Protocol):
    """The only channel implementation seam needed by the graph."""

    async def send(self, message: OutboundMessage) -> SendResult:
        """Deliver one normalized outbound message."""


class InboundChannelAdapter(Protocol):
    """Normalize an authenticated provider webhook into an envelope."""

    def normalize_inbound(
        self,
        payload: Mapping[str, object],
        *,
        tenant_id: UUID,
        user_id: UUID | None = None,
    ) -> IncomingEnvelope:
        """Return a provider-neutral inbound message."""
