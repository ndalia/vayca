"""Provider-neutral recommendation contracts, packs and deterministic ranking."""

from .config import (
    LoadedRecommendationPack,
    RecommendationPackLoader,
    default_pack_loader,
    next_question,
    validate_default_packs,
)
from .engine import ComponentRegistry, RecommendationEngine, default_engine
from .models import (
    Place,
    RecommendationCandidate,
    RecommendationCandidateEvaluation,
    RecommendationConstraints,
    RecommendationIntent,
    RecommendationRequest,
    RecommendationResult,
    TripContext,
)
from .providers import (
    CachedPlaceProvider,
    GooglePlacesProvider,
    PlaceProvider,
    SearchProviderPlaceAdapter,
    StaticPlaceProvider,
)

__all__ = [
    "ComponentRegistry",
    "CachedPlaceProvider",
    "GooglePlacesProvider",
    "LoadedRecommendationPack",
    "Place",
    "PlaceProvider",
    "RecommendationCandidate",
    "RecommendationCandidateEvaluation",
    "RecommendationConstraints",
    "RecommendationEngine",
    "RecommendationIntent",
    "RecommendationPackLoader",
    "RecommendationRequest",
    "RecommendationResult",
    "SearchProviderPlaceAdapter",
    "StaticPlaceProvider",
    "TripContext",
    "default_engine",
    "default_pack_loader",
    "next_question",
    "validate_default_packs",
]
