# Keeping VAYCA recommendations affordable

The product should stay conversational and personal without paying to research every candidate
in depth. Keep the existing deterministic destination, dietary and quality gates. Missing
information must stay unknown rather than becoming an invented claim.

## Target architecture for a very low-cost product

The first optimization below is an interim step, not the final cost target. Aim for under
**$0.05 per draft for discovery**, then separately budget model, messaging and infrastructure.
This is a design target, not an achieved production cost or a hard spending limit.

- One or two Grounding Lite discovery calls for a whole draft would cost $0.007–$0.014 at the
  initial paid rate, before additional verification. Validate coverage and accuracy first.
- For places already in the candidate pool, reorder, reject and substitute deterministically;
  do not repeat external discovery or regenerate the whole trip through a model.
- Use structured tap choices for common preference answers. Spend model tokens on free-form
  interpretation only when rules cannot handle the answer.
- Verify only selected stops using paid Places fields when the user needs hours, dietary
  evidence or other essential facts. Do not present unverified facts as confirmed.
- For still lower marginal cost, evaluate a small set of supported destination catalogs built
  from appropriately licensed open data such as Overture. Local lookup has hosting and update
  costs, but no Google search charge per user. Do not build a worldwide data service first.

Two Grounding Lite calls per draft would mean **$140 for 10,000 drafts** before free allowances,
verification, model and messaging charges. A realistic all-in target needs measured conversation
length and messaging rates; do not describe the entire product as free to run.

Open-data source: https://docs.overturemaps.org/guides/places/

## Implemented cost controls

- The default provider budget is **12 calls per recommendation request**, including the city
  lookup. Existing deployments with an explicit environment override keep that override.
- Sightseeing runs two searches at a time. It stops when the existing ranking/filtering rules
  find enough distinct eligible candidates, including the requested famous/local mix and meals.
  Each selected interest is searched, and explicit must-see queries are attempted first.
  The requested pool already includes spare alternatives. Geography and opening-window fit are
  still checked by the day planner, so early stopping can leave gaps in difficult destinations.
- City boundary lookup requests Pro fields only. It does not request ratings or prices.
- Venue searches retain ratings and review counts for the quality gate. Scheduled sightseeing
  also retains opening hours. Prices are requested for food searches or an explicit price limit.
- The Atmosphere vegetarian-food field is requested only for relevant food searches. Descriptions
  use the provider's category label when a richer description is unavailable; no extra description
  request or language-model call runs for every candidate.
- No automatic retry adds calls. Failed searches consume budget. Existing five-search hourly
  limits remain; Keep, Reject and Substitute operate on the current candidate pool without a
  new discovery search. Existing caching is not extended to retain Google content longer.
- Cache keys include policy, pack, requested count and call budget because these now affect how
  early retrieval stops. Candidate pools remain bounded at 200.

These changes are local until deployed. The API integration and database gate verify behavior
without making paid provider calls.

## Cost model for decisions

Use paid pricing for unit economics; free allowances are a development buffer. Track **cost per
completed trip**, including its drafts, searches, model calls and WhatsApp messages. A cheaper
individual request does not guarantee a cheaper trip if it requires more searches or verification.

Illustrative Google-only costs, USD, before free allowances and volume discounts:

| Example draft                                                             | Requests                                          | Estimated cost |
| ------------------------------------------------------------------------- | ------------------------------------------------- | -------------- |
| Previous full mixed search, no explicit must-sees                         | 1 Enterprise city lookup + 10 Atmosphere searches | $0.435         |
| Lean discovery, if four attraction searches and two food searches suffice | 1 Pro city lookup + 4 Enterprise + 2 Atmosphere   | $0.252         |
| Grounding Lite experiment                                                 | 5 requests, before any extra Places verification  | $0.035         |

At 10,000 drafts, those examples are about $4,350, $2,520 and $350 respectively, excluding
model, messaging and infrastructure costs. They are workload illustrations, not measured
production averages. The current 12-call search ceiling is at most $0.472 for Places searches
at these listed rates (1 Pro lookup plus 11 Atmosphere calls); optional routing is separate.

Google prices checked September 10, 2026:
https://developers.google.com/maps/billing-and-pricing/pricing

## Next provider: Grounding Lite trial

Grounding Lite offers 10,000 monthly requests at no charge, then $7 per 1,000 in the first paid
tier. It returns generated summaries with source references, place IDs and coordinates. It
is not a drop-in source of the structured ratings, dietary evidence and opening periods used
by the current planner. Do not relax those gates just to make a provider appear cheaper.

The first trial is one public Paris museum query asking for hours and ratings. Inspect returned
field structure and coordinates, without storing raw Google content or sending private trip
information. Before adopting it, compare additional food and ambiguous-destination cases and
measure total cost including any Places verification. Keep Google Maps attribution with results
and check the model's data handling against Grounding Lite's requirements. No automatic fallback
should call both providers on every request.

The Google Cloud service was not enabled when inspected. The live trial requires explicit
approval to enable it; the app stays on the existing Places provider meanwhile.

https://developers.google.com/maps/ai/grounding-lite

## Scale without adding machinery early

1. Use the existing call counts, failures, latency and cache-hit telemetry to measure drafts per
   completed trip and requests per successful draft. The generic `provider_estimated_cost` field
   is not a billing ledger; it currently does not model individual Google SKUs. Reconcile against
   Cloud Billing before making margin decisions.
2. At launch, assign a paid-cost allowance to each plan/tier. Include a bounded number of new
   drafts; routine edits and substitutions should stay local. Add more paid discovery only when
   the user asks for a genuinely new search.
3. Before multiple workers handle substantial traffic, reserve spend atomically in the existing
   database per user and billing period before provider calls. The current hourly count is not
   an atomic monthly spending cap. Budget alerts are notifications, not a spending stop.
4. Keep free Embed maps and Google Maps navigation links. Fetch live hours, weather or transport
   details only when relevant to the user's travel date or explicit request.
5. If Places becomes the dominant cost, evaluate open-data discovery with Google verification
   only for a short list. The repository already has an Overture provider seam; its hosting,
   freshness and venue coverage still need evidence before switching.

Do not add a new queue, cache service or search database solely for these optimizations. Google
place IDs may be retained indefinitely, but that does not grant unrestricted storage of all
Google place content: https://developers.google.com/maps/documentation/places/web-service/policies
