"""The public Cloud Run surface; tenant-scoped private APIs stay inaccessible."""

import re

UUID_PATH = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"


def allowed(method: str, path: str) -> bool:
    # These handlers still enforce operator authentication or itinerary access tokens.
    if method == "GET" and (
        path in {"/v1/admin/lab/suites", "/v1/admin/lab/history"}
        or re.fullmatch(r"/v1/admin/lab/evaluations/" + UUID_PATH, path)
        or path == "/v1/admin/lab/replanning/scenarios"
        or re.fullmatch(
            r"/v1/admin/lab/replanning/artifacts/[A-Za-z0-9-]{1,80}/"
            r"(?:run\.json|trace\.jsonl|proposal\.json|evaluation\.json|report\.md)",
            path,
        )
    ):
        return True
    if method == "POST" and (
        path
        in {
            "/v1/admin/lab/evaluations",
            "/v1/admin/lab/calibration",
            "/v1/admin/lab/comparison",
            "/v1/admin/lab/regression",
            "/v1/admin/lab/replanning/run",
            "/v1/admin/lab/replanning/batch",
            "/itinerary/api/undo",
            "/itinerary/api/share",
        }
        or re.fullmatch(
            r"/v1/admin/lab/candidates/" + UUID_PATH + r"/(?:approve|reject|release)", path
        )
        or re.fullmatch(r"/v1/admin/lab/cases/[A-Za-z0-9_.:-]{1,200}/accept", path)
        or re.fullmatch(
            r"/itinerary/api/drafts/" + UUID_PATH + r"/days/\d{4}-\d{2}-\d{2}/approve", path
        )
    ):
        return True
    if path == "/webhooks/whatsapp":
        return method in {"GET", "POST"}
    if method == "GET" and re.fullmatch(r"/v1/shares/[A-Za-z0-9_-]+", path):
        return True
    if method == "GET" and re.fullmatch(
        r"/v1/admin/runs/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", path
    ):
        return True
    if method == "GET" and (
        re.fullmatch(
            r"/v1/admin/lab/sessions/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
            path,
        )
        or re.fullmatch(
            r"/v1/admin/lab/jobs/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
            path,
        )
    ):
        return True
    if method == "GET" and re.fullmatch(
        r"/itinerary/api/places/plans/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
        path,
    ):
        return True
    if method == "GET":
        return path in {
            "/",
            "/health",
            "/admin",
            "/admin/assets/app.js",
            "/admin/assets/style.css",
            "/admin/lab",
            "/admin/lab/replanning",
            "/admin/lab/assets/app.js",
            "/admin/lab/assets/style.css",
            "/admin/lab/assets/replanning.js",
            "/admin/lab/assets/replanning.css",
            "/itinerary",
            "/itinerary/assets/editor.js",
            "/itinerary/assets/style.css",
            "/itinerary/sw.js",
            "/itinerary/api",
            "/script.js",
            "/styles.css",
            "/v1/admin/costs",
        } or path.startswith("/assets/")
    if method == "POST":
        if path == "/v1/admin/lab/sessions":
            return True
        if re.fullmatch(
            r"/v1/admin/lab/sessions/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/"
            r"(?:reset|messages|feedback|export)",
            path,
        ):
            return True
        if re.fullmatch(
            r"/v1/admin/lab/jobs/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/trigger",
            path,
        ):
            return True
        if re.fullmatch(
            r"/v1/admin/lab/sessions/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/"
            r"approvals/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
            path,
        ):
            return True
        return path in {
            "/itinerary/api/items",
            "/itinerary/api/reorder",
            "/itinerary/api/recommendations",
            "/itinerary/api/places/day",
            "/itinerary/api/places/replan",
        }
    return method == "PUT" and bool(
        re.fullmatch(
            r"/itinerary/api/items/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", path
        )
    )
