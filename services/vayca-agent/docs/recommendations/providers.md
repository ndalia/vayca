# Providers and retention

`PlaceProvider`, `EvidenceProvider`, `EditorialProvider`, `AvailabilityProvider`, and `PersonalizationProvider` are independent seams. The engine depends on normalized `Place` values rather than a provider SDK.

Google Places (New) is available through `RECOMMENDATION_PROVIDER=google_places`. Its field mask is intentionally narrow: identity, display name, address, location, category, rating, rating count, price level, business status, and Maps URI. Raw provider payloads are not stored.

For broad discovery followed by bounded Google enrichment, use `RECOMMENDATION_PROVIDER=overture_google` with both `OVERTURE_PLACES_BASE_URL` and `GOOGLE_PLACES_API_KEY`. Overture confidence remains an existence signal; it cannot make a place recommendable without Google or other quality evidence.

Search-backed recommendations remain available as a source-checked fallback. Provider calls are bounded by `RECOMMENDATION_PROVIDER_CALL_BUDGET`; failures and latency are persisted with the request.

On WhatsApp, set `WHATSAPP_RECOMMENDATION_FLOW_ID` to a published Meta Flow
whose `RECOMMENDATIONS` screen returns the selected option id. Vayca uses
native reply buttons when this is unset, so local tests do not depend on Meta.
