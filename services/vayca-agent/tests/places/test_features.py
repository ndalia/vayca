from vayca_agent.places.features import (
    FeatureContext,
    FriendSignal,
    SimilarTasteSignal,
    TasteSignal,
    build_features,
    rank_places,
)


def _place(identifier, category, *, lat=37.78, lon=-122.42):
    return {
        "id": identifier,
        "vayca_place_id": identifier,
        "name": identifier,
        "categories": [category],
        "cuisines": [category],
        "latitude": lat,
        "longitude": lon,
    }


def test_explicit_taste_changes_order_without_inference():
    places = [_place("sushi", "sushi"), _place("italian", "italian")]
    context = FeatureContext(latitude=37.78, longitude=-122.42)

    cold = rank_places(places, context)
    personalized = rank_places(
        places,
        context,
        taste_signals=[TasteSignal(attribute="italian", value=1, explicit=True)],
    )

    assert [item[0]["id"] for item in cold] == ["sushi", "italian"]
    assert [item[0]["id"] for item in personalized] == ["italian", "sushi"]


def test_private_friend_signal_is_ignored_and_explicit_shared_signal_is_separate():
    place = _place("museum", "museum")
    private = FriendSignal(
        place_id="museum", interaction="liked", source_user_id="friend", shared=False
    )
    shared = private.model_copy(update={"shared": True})

    private_names = {
        item.name: item
        for item in build_features(place, FeatureContext(), friend_signals=[private])
    }
    shared_names = {
        item.name: item for item in build_features(place, FeatureContext(), friend_signals=[shared])
    }

    assert private_names["friend_affinity"].available is True
    assert private_names["friend_affinity"].normalized_value == 0.5
    assert shared_names["friend_affinity"].normalized_value == 1
    assert "similar_taste_affinity" in shared_names


def test_similar_taste_does_not_become_friend_affinity():
    place = _place("park", "outdoors")
    features = build_features(
        place,
        FeatureContext(),
        similar_signals=[SimilarTasteSignal(place_id="park", score=0.9, evidence_count=3)],
    )
    by_name = {item.name: item for item in features}

    assert by_name["similar_taste_affinity"].normalized_value == 0.9
    assert by_name["friend_affinity"].normalized_value == 0.5
