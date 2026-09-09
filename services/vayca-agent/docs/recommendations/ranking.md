# Ranking and quality

The policy file under `src/vayca_agent/recommendation_policies/` is versioned and loaded at runtime. Each candidate receives:

- existence and operational evidence,
- global quality,
- recommendation confidence,
- a `PROVEN_ONLY` eligibility decision,
- context, route, itinerary, and detour features.

Intent profiles change weights for requests such as “best”, “nearby”, “along the way”, “quick”, and “worth the detour”. The response records the selected profile and policy version so a result can be explained later.

Hard constraints are filters, not soft ranking signals. An itinerary window rejects a place whose expected duration exceeds the available gap when that duration is known.
