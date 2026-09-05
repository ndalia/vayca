"""Channel adapters for the VAYCA agent service."""

from .base import ChannelAdapter, InboundChannelAdapter
from .console import ConsoleChannelAdapter
from .loopmessage import (
    LOOPMESSAGE_SEND_URL,
    LoopMessageAdapter,
    LoopMessageChannelAdapter,
    LoopMessageWebhookAuthError,
    normalize_loopmessage_inbound,
    require_loopmessage_webhook_auth,
    validate_loopmessage_webhook,
)
from .registry import ChannelRegistry, build_channel_registry
from .resend import (
    ResendChannelAdapter,
    ResendEmailAdapter,
    ResendWebhookVerificationError,
    normalize_resend_inbound,
    resend_delivery_id,
)
from .whatsapp import (
    DownloadedAttachment,
    WhatsAppChannelAdapter,
    WhatsAppWebhookAuthError,
    normalize_whatsapp_inbound,
    validate_whatsapp_signature,
)

__all__ = [
    "LOOPMESSAGE_SEND_URL",
    "ChannelAdapter",
    "ChannelRegistry",
    "ConsoleChannelAdapter",
    "DownloadedAttachment",
    "InboundChannelAdapter",
    "LoopMessageAdapter",
    "LoopMessageChannelAdapter",
    "LoopMessageWebhookAuthError",
    "ResendChannelAdapter",
    "ResendEmailAdapter",
    "ResendWebhookVerificationError",
    "WhatsAppChannelAdapter",
    "WhatsAppWebhookAuthError",
    "build_channel_registry",
    "normalize_loopmessage_inbound",
    "normalize_resend_inbound",
    "normalize_whatsapp_inbound",
    "require_loopmessage_webhook_auth",
    "resend_delivery_id",
    "validate_loopmessage_webhook",
    "validate_whatsapp_signature",
]
