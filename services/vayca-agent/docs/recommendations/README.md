# VAYCA recommendations

The recommendation path is a read-only, evidence-bound pipeline:

1. A tenant-scoped request is parsed into intent and hard constraints.
2. A configured place provider returns normalized candidates.
3. Filters remove candidates that violate dietary, price, open-time, or itinerary-window constraints.
4. VAYCA resolves provider identities to tenant-scoped canonical places and assesses existence, quality, and confidence separately.
5. The ranking policy combines context, quality, route fit, and itinerary fit.
6. The request, candidate snapshots, evidence, score version, provider budget, and telemetry are persisted.

The default `PROVEN_ONLY` policy prefers precision over recall. If too few candidates pass, the response contains fewer options rather than unverified guesses.

## Provider configuration

Use the existing `.env` settings:

```dotenv
RECOMMENDATION_PROVIDER=google_places
GOOGLE_PLACES_API_KEY=...
GOOGLE_ROUTES_ENABLED=false
RECOMMENDATION_PROVIDER_CALL_BUDGET=25
```

The runtime keeps Google payloads identifier-only in candidate snapshots. Enable Routes only when route-aware ranking is needed and the Maps API is enabled for the same key.

## WhatsApp selection

Preference questions use the configured WhatsApp Flow (`WHATSAPP_PREFERENCE_FLOW_ID`) and fall back to native reply buttons. Recommendation results remain read-only and are never booked automatically; users can select an option to add it as an idea through the itinerary conversation.
