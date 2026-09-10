# Trusted recommendations

VAYCA recommendations are a bounded, provider-neutral pipeline:

1. A request carries the authenticated user/trip, intent, hard constraints, location intent, and route context.
2. A provider adapter returns normalized `Place` records. Google Places is optional and uses a field mask; the rest of the engine does not depend on its SDK.
3. The quality gate separates existence, operational status, evidence freshness, review volume, source consensus, and quality. `PROVEN_ONLY` is the default cold-start policy. It may return fewer results; it never pads with weak or closed places.
4. The deterministic ranker records feature contributions, quality tier, confidence, and route/itinerary fit. Provider identifiers and derived assessments are durable provenance; Google payloads are not retained in candidate snapshots.

## Provider seams

`PlaceProvider` handles normalized retrieval. `EvidenceProvider`, `EditorialProvider`, `AvailabilityProvider`, and `PersonalizationProvider` are optional seams for later evidence sources and user-scoped signals. `GooglePlacesProvider` supplies existence and review facts; `GoogleRoutesProvider` is opt-in with `GOOGLE_ROUTES_ENABLED=true` because route calls are metered. The existing maps provider is adapted for local/test route calculations.

## Route and itinerary context

Requests can specify `ALONG_ROUTE`, `NEAR_NEXT_ITINERARY_STOP`, `NEAR_HOTEL`, or another location intent, plus a detour preference. When origin and destination are known, the engine compares the baseline route with origin → place → destination using a routing provider. Straight-line distance is never presented as a detour. Calls are capped to the first 20 retrieved candidates until batching or a route-matrix provider is justified.

## WhatsApp interaction

When a WhatsApp Flow is configured, preference prompts contain only the question and a tap instruction; the options are rendered by the native Flow. Text and native button fallbacks remain available when no Flow ID is configured. Flow tokens are scoped to the pending question and rejected when expired or mismatched.

Full sightseeing plans ask three short questions before searching: famous-versus-local balance,
activities per day, and interests (culture/history, food/local life, outdoors, or a typed mix).
The same questions are available in the private itinerary editor. Interests are stored with the
owned trip's draft and included in provider cache keys and request provenance. They choose the
actual Google search themes, interleaved across selected interests within the existing four-theme,
eight-search maximum; they do not guarantee every result fits a category. Unsupported or negative
free-text answers ask for clarification instead of silently becoming positive preferences.
Older drafts without an interest answer retain the mixed default. This is a trip-specific choice,
not a permanent personal preference or a new model call.

“Plan my trip” and “help me plan our Paris trip” use the owned selected trip and its full
date range. They do not create another trip or restart a stale creation prompt. If no trip
exists, the agent asks for the destination and dates. Creating a trip of up to 30 days now
immediately offers the same tap-based planning questions, and completing them builds the
whole day-by-day draft. “Create a new trip” remains a separate action. Missing hours or
insufficient fitting places are still disclosed; a requested daily count is not padded.

## Evaluation and extension

Quality, identity, route, provider normalization, and Flow behavior have deterministic tests. New providers should normalize into `Place`, return short-lived `ProviderEvidence`, declare retention limits, and add a golden case for a failure mode (weak evidence, closed place, ambiguous identity, route detour, or stale data) before becoming the default.
