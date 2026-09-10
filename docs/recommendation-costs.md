# Keeping VAYCA recommendations affordable

Use cheap sourced discovery first, structured checks only for essential constraints, and the
existing candidate pool for ordinary edits. Missing facts stay unknown.

## Implemented tiers

1. **Discover:** `RECOMMENDATION_PROVIDER=google_grounding` uses one Places Pro city-boundary
   lookup, then one Grounding Lite search for attractions and, when requested, one for food.
   Coordinates must fall inside the destination. Generated summaries retain Google Maps source
   links. Their prose is not converted into structured ratings, opening hours or dietary claims.
   These options use the existing Discovery quality tier and are labeled as discovery suggestions.
2. **Check essentials:** `GROUNDING_VERIFICATION_BUDGET` defaults to 2 and permits 0–2 Place
   Details calls per request. Explicit opening-time or price constraints trigger checks; dietary
   requests trigger restaurant checks. The vegetarian field is requested only when needed.
   Unverified dietary facts still fail the existing dietary filter. With a small budget, some
   requested meals or stops may remain open. This does not certify allergy safety.
3. **Edit locally:** Keep, Reject and Substitute reuse the current candidate pool. A new discovery
   search happens only through the existing conversational search flow. No model call is added
   to process every candidate, and no automatic paid fallback or retry follows a failed search.

Grounding is capped at two discovery calls and two verification calls, plus the city lookup,
within the existing 12-call overall ceiling. Up to 20 places are accepted from each discovery
response (40 total); long or demanding trips can have open slots. Famous/local balance and
must-sees are query preferences, not guaranteed coverage. Google responses are not added to a
shared provider cache on this path. Existing owned drafts retain their current persistence policy;
this change does not extend Google-content retention.

The separate server key is restricted to `mapstools.googleapis.com` and stored only in ignored
local configuration. Both `GOOGLE_MAPS_GROUNDING_API_KEY` and `GOOGLE_PLACES_API_KEY` are required.
The existing `google_places` provider remains selectable for richer retrieval; it uses progressive
batches and field masks with a 12-call ceiling. Google Routes, if explicitly enabled, is separate.

## Unit economics

Illustrative Google-only USD costs at the initial paid rates, before free allowances and volume
discounts. These are request-budget calculations, not measured production averages or total trip
costs. A trip can involve multiple drafts/searches.

| Draft                               | Requests                                          | Estimated cost |
| ----------------------------------- | ------------------------------------------------- | -------------- |
| Attractions discovery               | 1 Pro city lookup + 1 Grounding                   | $0.039         |
| Attractions and food discovery      | 1 Pro city lookup + 2 Grounding                   | $0.046         |
| Discovery plus two essential checks | Above + up to 2 Atmosphere Place Details          | Up to $0.096   |
| Previous full mixed Places search   | 1 Enterprise city lookup + 10 Atmosphere searches | $0.435         |

At 10,000 drafts, discovery is approximately **$390–$460**, or up to **$960** with two essential
checks on every draft, before free allowances, model, WhatsApp and infrastructure charges.
The city lookup is included: two Grounding calls alone cost 1.4 cents, but are not the whole path.

Grounding Lite includes 10,000 monthly requests at no charge, then $7 per 1,000 in the first paid
tier. Text Search Pro is $32 per 1,000; Place Details Enterprise is $20 per 1,000 and Enterprise

- Atmosphere is $25 per 1,000. Free allowances are a development buffer, not a scaling strategy.
  Maps Embed and Google Maps URLs keep map display/navigation inexpensive.

Prices checked September 10, 2026:
https://developers.google.com/maps/billing-and-pricing/pricing

## Validation and rollout

The Google Cloud service and dedicated restricted key are configured. A live public Paris query
through the new provider and ranking engine returned five museums using exactly two calls,
with no invented structured ratings. Mocked tests cover destination rejection, zero/two-check
budgets, dietary rejection and failure without a paid fallback. The conversational integration
also exercises Discovery-tier candidates. No private trip data was used in the live probe.

The local configuration uses Grounding Lite. Production deployment and production spend are not
verified. The API does not promise live opening hours, ticket availability or food suitability
from a generated summary alone. Sources must stay with grounded output, including WhatsApp text.

Provider reference: https://developers.google.com/maps/ai/grounding-lite

## Scale without adding machinery early

- Measure cost per completed trip using drafts, provider calls, model tokens and WhatsApp usage.
  Existing `provider_estimated_cost` telemetry is not a SKU-aware billing ledger. Reconcile it
  with Cloud Billing before using it for margins.
- Give each eventual product tier a bounded allowance of new drafts. Keep routine edits local.
  Before substantial multi-worker traffic, reserve spend atomically in the existing database
  per user and billing period. The current hourly search limit is not a monthly hard spending cap;
  Google budget alerts also do not stop spending.
- Use structured tap choices for common preferences; spend model tokens on free-form input only
  when existing deterministic handling cannot interpret it.
- If discovery dominates cost, evaluate licensed open-data catalogs for a few supported cities
  (for example Overture), with Google verification for selected stops. The repository has an
  Overture seam, but its coverage, freshness and hosting still need validation. Do not build a
  worldwide data service or a new queue/cache/search service in anticipation of scale.

Open-data source: https://docs.overturemaps.org/guides/places/
Google place IDs may be retained indefinitely; this does not grant unrestricted storage of all
place content: https://developers.google.com/maps/documentation/places/web-service/policies
