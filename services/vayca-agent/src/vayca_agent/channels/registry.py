"""Provider-neutral channel lookup."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from pydantic import SecretStr

from vayca_agent.domain.messages import OutboundMessage, SendResult

from .base import ChannelAdapter


class ChannelRegistry:
    """Resolve a named channel adapter without coupling callers to providers."""

    def __init__(self, adapters: Mapping[str, ChannelAdapter] | None = None) -> None:
        self._adapters: dict[str, ChannelAdapter] = dict(adapters or {})

    def register(self, name: str | ChannelAdapter, adapter: ChannelAdapter | None = None) -> None:
        if adapter is None:
            if isinstance(name, str):
                raise TypeError("register requires a channel adapter")
            adapter = name
            name = getattr(adapter, "name", adapter.__class__.__name__.lower())
        if not isinstance(name, str):
            raise TypeError("register requires a channel name and adapter")
        self._adapters[name] = adapter

    def get(self, name: str) -> ChannelAdapter | None:
        return self._adapters.get(name)

    def require(self, name: str) -> ChannelAdapter:
        adapter = self.get(name)
        if adapter is None:
            raise KeyError(f"channel adapter is not registered: {name}")
        return adapter

    async def send(self, name: str, message: OutboundMessage) -> SendResult:
        return await self.require(name).send(message)

    def names(self) -> tuple[str, ...]:
        return tuple(self._adapters)


def build_channel_registry(settings: Any | None = None) -> ChannelRegistry:
    """Build local defaults and opt-in configured external adapters."""

    from .console import ConsoleChannelAdapter

    local = getattr(settings, "app_env", "development") in {"development", "test"}
    registry = ChannelRegistry({"console": ConsoleChannelAdapter()} if local else {})
    if settings is None:
        return registry

    loop_key = getattr(settings, "loopmessage_api_key", None)
    loop_sender = getattr(settings, "loopmessage_sender_id", None)
    if loop_key:
        from .loopmessage import LoopMessageChannelAdapter

        registry.register(
            "loopmessage",
            LoopMessageChannelAdapter(
                loop_key,
                loop_sender,
                getattr(settings, "loopmessage_webhook_token", None),
            ),
        )

    whatsapp_access = getattr(settings, "whatsapp_access_token", None)
    whatsapp_phone_id = getattr(settings, "whatsapp_phone_number_id", None)
    whatsapp_secret = getattr(settings, "whatsapp_app_secret", None)
    whatsapp_verify = getattr(settings, "whatsapp_verify_token", None)
    if not local and any((whatsapp_access, whatsapp_phone_id, whatsapp_secret, whatsapp_verify)):
        if not all(
            str(value.get_secret_value() if isinstance(value, SecretStr) else value or "").strip()
            for value in (whatsapp_access, whatsapp_phone_id, whatsapp_secret, whatsapp_verify)
        ):
            raise ValueError(
                "All four WhatsApp credentials are required when WhatsApp is configured"
            )
    if all((whatsapp_access, whatsapp_phone_id, whatsapp_secret, whatsapp_verify)):
        from .whatsapp import WhatsAppChannelAdapter

        registry.register(
            "whatsapp",
            WhatsAppChannelAdapter(
                access_token=cast(str | SecretStr, whatsapp_access),
                phone_number_id=str(whatsapp_phone_id),
                app_secret=cast(str | SecretStr, whatsapp_secret),
                verify_token=cast(str | SecretStr, whatsapp_verify),
                api_version=str(getattr(settings, "whatsapp_api_version", "v21.0")),
            ),
        )

    resend_key = getattr(settings, "resend_api_key", None)
    resend_from = getattr(settings, "resend_from_email", None)
    if resend_key and resend_from:
        from .resend import ResendChannelAdapter

        registry.register(
            "resend",
            ResendChannelAdapter(
                resend_key,
                resend_from,
                webhook_secret=getattr(settings, "resend_webhook_secret", None),
            ),
        )
    return registry
