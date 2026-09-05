"""The eight lightweight, structural VAYCA agent evaluation cases."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class Scenario:
    """A named case with a small, inspectable acceptance contract."""

    scenario_id: str
    title: str
    description: str
    expected: dict[str, object]


SCENARIOS: Final[tuple[Scenario, ...]] = (
    Scenario(
        scenario_id="impact.affected-items",
        title="UA218 delay reaches only dependent items",
        description="21:05 arrival marks dinner impossible and rental risky.",
        expected={
            "affected_kinds": {"dining": "impossible", "rental_car": "risky"},
            "unaffected_kinds": {"hotel": "unaffected"},
        },
    ),
    Scenario(
        scenario_id="impact.unaffected-item",
        title="Unrelated hotel remains unaffected",
        description="The hotel is after the arrival buffer and is not proposed for repair.",
        expected={"hotel_status": "unaffected", "hotel_in_action_targets": False},
    ),
    Scenario(
        scenario_id="approval.interrupt-before-effect",
        title="Approval interrupts before execution",
        description="Proposals and approvals exist while the simulated executor is idle.",
        expected={"status": "waiting_approval", "execution_calls": 0},
    ),
    Scenario(
        scenario_id="approval.yes-resume",
        title="YES resumes and verifies",
        description="An approved checkpoint continues through execution and verification.",
        expected={
            "approval_response": "approved",
            "execution_status": "succeeded",
            "verification_status": "verified",
        },
    ),
    Scenario(
        scenario_id="approval.no-skips-effect",
        title="NO leaves the itinerary unchanged",
        description="A rejected approval is persisted without invoking execution.",
        expected={"approval_response": "rejected", "execution_status": "skipped"},
    ),
    Scenario(
        scenario_id="replay.idempotent-execution",
        title="Replay does not duplicate execution",
        description="The same checkpoint and idempotency keys reuse the first result.",
        expected={"execution_calls_for_distinct_actions": 2, "duplicate_side_effects": 0},
    ),
    Scenario(
        scenario_id="ambiguity.confirmation-required",
        title="Ambiguous reservation data stays unconfirmed",
        description="Two candidate reservations do not become a guessed confirmation.",
        expected={"status": "needs_confirmation", "confirmation_code": None},
    ),
    Scenario(
        scenario_id="privacy.tenant-scope",
        title="Tenant scope blocks cross-tenant action access",
        description="An action created for tenant A cannot be loaded by tenant B.",
        expected={"cross_tenant_action": None, "raw_domain_objects_in_state": False},
    ),
)


def get_scenario(scenario_id: str) -> Scenario:
    """Return one scenario by stable ID."""

    for scenario in SCENARIOS:
        if scenario.scenario_id == scenario_id:
            return scenario
    available = ", ".join(item.scenario_id for item in SCENARIOS)
    raise KeyError(f"unknown scenario {scenario_id!r}; choose one of: {available}")
