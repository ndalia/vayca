# Providers and retention

`PlaceProvider`, `EvidenceProvider`, `EditorialProvider`, `AvailabilityProvider`, and `PersonalizationProvider` are independent seams. The engine depends on normalized `Place` values rather than a provider SDK.

Google Places (New) is available through `RECOMMENDATION_PROVIDER=google_places`. Its field mask is intentionally narrow: identity, display name, address, location, category, rating, rating count, price level, business status, and Maps URI. Raw provider payloads are not stored.

Search-backed recommendations remain available as a source-checked fallback. Provider calls are bounded by `RECOMMENDATION_PROVIDER_CALL_BUDGET`; failures and latency are persisted with the request.
