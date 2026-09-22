import pytest

from vayca_agent.api.public_routes import allowed

IDENTIFIER = "11111111-1111-4111-8111-111111111111"


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/v1/admin/lab/suites"),
        ("GET", "/v1/admin/lab/history"),
        ("GET", "/v1/admin/lab/failures"),
        ("GET", f"/v1/admin/lab/failures/{IDENTIFIER}"),
        ("GET", "/v1/admin/lab/replanning/scenarios"),
        ("GET", "/v1/admin/lab/scenario-versions"),
        ("GET", f"/v1/admin/lab/scenario-versions/{IDENTIFIER}"),
        ("GET", f"/v1/admin/lab/runs/{IDENTIFIER}/compare"),
        ("GET", f"/v1/admin/lab/runs/{IDENTIFIER}/recommendations"),
        ("GET", "/admin/lab/replanning"),
        ("GET", "/admin/lab/assets/replanning.js"),
        ("GET", "/admin/lab/assets/replanning.css"),
        ("GET", "/admin/lab/assets/mock-review.js"),
        ("GET", f"/v1/admin/lab/sessions/{IDENTIFIER}/consumer-review"),
        ("GET", f"/v1/admin/lab/evaluations/{IDENTIFIER}"),
        ("POST", "/v1/admin/lab/evaluations"),
        ("POST", "/v1/admin/lab/calibration"),
        ("POST", "/v1/admin/lab/comparison"),
        ("POST", "/v1/admin/lab/regression"),
        ("POST", "/v1/admin/lab/scenario-versions"),
        ("POST", f"/v1/admin/lab/runs/{IDENTIFIER}/regression"),
        ("POST", f"/v1/admin/lab/failures/{IDENTIFIER}/regression"),
        ("POST", "/v1/admin/lab/replanning/run"),
        ("POST", "/v1/admin/lab/replanning/batch"),
        ("POST", "/v1/admin/lab/mock-webhook"),
        ("POST", f"/v1/admin/lab/sessions/{IDENTIFIER}/consumer-review/luna"),
        ("POST", f"/v1/admin/lab/candidates/{IDENTIFIER}/approve"),
        ("POST", "/itinerary/api/undo"),
        ("POST", "/itinerary/api/share"),
        ("POST", "/itinerary/api/preserve"),
        ("GET", "/itinerary/api/shares"),
        ("GET", "/itinerary/api/invitation"),
        ("GET", f"/itinerary/api/items/{IDENTIFIER}/photo"),
        ("DELETE", f"/itinerary/api/shares/{IDENTIFIER}"),
        ("POST", f"/itinerary/api/drafts/{IDENTIFIER}/days/2026-10-10/approve"),
    ],
)
def test_authenticated_operator_and_itinerary_handlers_are_reachable(method, path):
    assert allowed(method, path)


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/v1/trips"),
        ("POST", "/v1/messages"),
        ("DELETE", "/v1/admin/lab/evaluations"),
        ("POST", "/v1/admin/lab/candidates/invalid/approve"),
        ("GET", "/v1/admin/lab/scenario-versions/not-a-uuid"),
        ("POST", f"/itinerary/api/drafts/{IDENTIFIER}/days/invalid/approve"),
    ],
)
def test_new_allowlist_does_not_expose_private_or_unrecognized_operations(method, path):
    assert not allowed(method, path)
