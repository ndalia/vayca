# Architecture

`services/recommendations.py` is the application boundary. It builds a tenant/user/trip-scoped `RecommendationRequest`, derives bounded itinerary context, and invokes the provider-neutral `RecommendationEngine`.

The engine owns deterministic filtering and ranking. Provider adapters only retrieve or normalize facts. `RecommendationStore` writes the request lifecycle and canonical place/evidence/score records in the same tenant scope.

No recommendation path mutates a trip or makes a booking. Adding an idea still goes through the existing plan confirmation flow.
