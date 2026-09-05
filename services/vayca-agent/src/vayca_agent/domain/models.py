"""Compatibility import surface for the core domain records."""

from .actions import AuditLog, ExecutionRecord, ProposedAction
from .approvals import Approval
from .events import AgentEvent, ExternalEvent
from .identity import Trip, User
from .trips import TripDependency, TripItem

__all__ = [
    "AgentEvent",
    "Approval",
    "AuditLog",
    "ExecutionRecord",
    "ExternalEvent",
    "ProposedAction",
    "Trip",
    "TripDependency",
    "TripItem",
    "User",
]
