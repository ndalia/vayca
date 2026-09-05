"""Stable string enums shared by domain contracts."""

from enum import StrEnum


class TripStatus(StrEnum):
    PLANNED = "planned"
    ACTIVE = "active"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class TripItemKind(StrEnum):
    FLIGHT = "flight"
    HOTEL = "hotel"
    DINING = "dining"
    RENTAL_CAR = "rental_car"
    ACTIVITY = "activity"
    TRANSIT = "transit"
    OTHER = "other"


class DependencyType(StrEnum):
    AFTER = "after"
    BEFORE = "before"
    CONNECTS_TO = "connects_to"
    REQUIRES = "requires"


class Channel(StrEnum):
    IMESSAGE = "imessage"
    SMS = "sms"
    RCS = "rcs"
    WHATSAPP = "whatsapp"
    EMAIL = "email"
    APP = "app"
    WEB = "web"
    TEST = "test"


class EventProcessingStatus(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"
    IGNORED = "ignored"


class ActionType(StrEnum):
    RESEARCH_OPTIONS = "research_options"
    UPDATE_TRIP_ITEM = "update_trip_item"
    RESCHEDULE_FLIGHT = "reschedule_flight"
    CANCEL_RESERVATION = "cancel_reservation"
    BOOK_RESERVATION = "book_reservation"
    CONTACT_PROVIDER = "contact_provider"
    SEND_MESSAGE = "send_message"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ExecutionStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class PolicyDecisionType(StrEnum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"
