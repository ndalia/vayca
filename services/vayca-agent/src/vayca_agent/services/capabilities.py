"""Small typed capability catalog for agent and API integrations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vayca_agent.api.schemas import (
    FriendRequestCreate,
    PersonCreateRequest,
    ShareClaimRequest,
    ShareCreateRequest,
    TripCopyRequest,
    TripJoinRequest,
    TripPersonRequest,
)


@dataclass(frozen=True)
class Capability:
    key: str
    description: str
    input_model: type[Any] | None
    permission: str
    risk_level: str
    mutates_state: bool
    version: str = "v1"

    def describe(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "description": self.description,
            "input_schema": self.input_model.__name__ if self.input_model else None,
            "permission": self.permission,
            "risk_level": self.risk_level,
            "mutates_state": self.mutates_state,
            "version": self.version,
        }


class CapabilityRegistry:
    def __init__(self, capabilities: tuple[Capability, ...]) -> None:
        self._capabilities = {capability.key: capability for capability in capabilities}

    def get(self, key: str) -> Capability:
        try:
            return self._capabilities[key]
        except KeyError as exc:
            raise KeyError(f"unknown capability: {key}") from exc

    def describe(self) -> list[dict[str, Any]]:
        return [self._capabilities[key].describe() for key in sorted(self._capabilities)]


SOCIAL_CAPABILITIES = CapabilityRegistry(
    (
        Capability(
            "share_trip",
            "Create a scoped, expiring trip share grant.",
            ShareCreateRequest,
            "trip_owner",
            "low",
            True,
        ),
        Capability(
            "claim_trip_share",
            "Claim a trip share after authenticated recipient checks.",
            ShareClaimRequest,
            "authenticated_user",
            "medium",
            True,
        ),
        Capability(
            "save_trip",
            "Save a permitted trip without changing its source.",
            None,
            "trip_view_and_save",
            "low",
            True,
        ),
        Capability(
            "copy_trip",
            "Copy a permitted trip into a new owner-scoped itinerary.",
            TripCopyRequest,
            "trip_view_and_copy",
            "medium",
            True,
        ),
        Capability(
            "join_trip",
            "Join a trip only when a share grant explicitly permits it.",
            TripJoinRequest,
            "trip_share_join",
            "medium",
            True,
        ),
        Capability(
            "create_person",
            "Create a non-user travel person in the current tenant.",
            PersonCreateRequest,
            "authenticated_user",
            "low",
            True,
        ),
        Capability(
            "add_trip_person",
            "Attach a non-user person to an owner-scoped trip.",
            TripPersonRequest,
            "trip_owner",
            "low",
            True,
        ),
        Capability(
            "send_friend_request",
            "Send an explicit friend request; sharing never implies friendship.",
            FriendRequestCreate,
            "authenticated_user",
            "medium",
            True,
        ),
        Capability(
            "record_signal",
            "Record a provenance-bearing behavioral signal.",
            None,
            "authenticated_user",
            "low",
            True,
        ),
    )
)


__all__ = ["Capability", "CapabilityRegistry", "SOCIAL_CAPABILITIES"]
