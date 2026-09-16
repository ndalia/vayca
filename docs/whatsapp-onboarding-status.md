# WhatsApp MVP status — September 4, 2026

## Running locally

- Native interactive reply buttons now handle small trip lists and photo grouping choices; four to ten choices use WhatsApp's list picker. Long messages or larger lists retain a text fallback. Button IDs bind exact owned trips and pending photos; stale photo choices are rejected. Flow forms are not needed for these in-chat choices.
- Trip questions match explicit airport codes, airport cities and flight numbers against only the sender's owned trips. A unique explicit match takes precedence over the previously selected trip; ambiguous or conflicting clues require clarification.
- “What time is my Seattle flight?” uses the saved schedule, not the flight-status API. Verified against the local SEA–SFO record: DL2635, September 10, 5:51 PM PDT.
- New “Hi Vayca” conversations explain recommendations, trip planning, future idea saving and booking-photo organization, then collect travel interests and pace before offering the existing actions.
- WhatsApp inbound messages receive a best-effort read/typing signal after durable receipt and a thumbs-up reaction after the reply intent commits; these signals never affect inbox recovery.
- Draft Flow completions validate a short-lived, sender-conversation-bound token and save travel interests, pace, optional food preferences and existing home/reminder preferences. Preference consent is recorded; delivery remains disabled. STOP revokes consent.

## Meta account artifacts

- Draft onboarding Flow: `2241142453112621`, `Vayca onboarding v1`. JSON: `services/vayca-agent/assets/whatsapp/onboarding.json`. Meta validation passed with no errors.
- Utility template: `1414257223970019`, `vayca_checkin_reminder_v1`. Submitted; latest status PENDING. Definition: `services/vayca-agent/assets/whatsapp/checkin-reminder-template.json`.
- Draft send failed with Meta `139000: Integrity requirements not met`.
- Flow health details reported WABA `141006` (payment method issue) and business `141010` (business verification incomplete). The Flow definition and app were available. Account review status APPROVED is not the same as business verification.
- `WHATSAPP_ONBOARDING_FLOW_ID` is intentionally unset locally while blocked. Text replies remain enabled. Setting it enables draft-only onboarding sends; it does not publish the Flow or enable reminders.

## Not enabled

- Automated 24-hour check-in reminders, proactive weather/status messages and their delivery worker are not enabled. Consent alone does not enable them. Template approval, account readiness, an always-running worker, durable delivery deduplication and explicit activation are still required.
- Trip-summary screens in Flows are not implemented; itinerary answers remain text cards.
- Invitations and shared-trip coordination are not implemented. An invitee need not install Vayca, but must opt in before proactive WhatsApp contact. Do not forward private source photos/chat history. Any future invitation must bind an accepted, scoped membership and enforce owner-approved sharing.
- No new recipients were contacted, no payment method was added, and nothing was published.

Verification: 50 service/channel/API/graph tests and 4 isolated PostgreSQL integration tests passed; targeted lint/format checks passed. Phone display of the Flow remains blocked by Meta, not verified.
