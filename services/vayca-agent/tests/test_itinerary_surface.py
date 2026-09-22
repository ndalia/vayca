"""Contract checks for the traveler-facing responsive itinerary shell."""

from pathlib import Path

STATIC = Path(__file__).parents[1] / "src" / "vayca_agent" / "static" / "itinerary"


def test_itinerary_shell_uses_one_shared_replan_panel() -> None:
    html = (STATIC / "index.html").read_text()

    for element_id in (
        "trip-tabs",
        "trip-cover",
        "trip-cover-image",
        "trip-cover-caption",
        "traveler-context",
        "traveler-context-items",
        "today-strip",
        "today-summary",
        "today-now",
        "today-live",
        "replan-quick-options",
        "day-plan-view",
        "saved-view",
        "details-view",
        "desktop-replan-slot",
        "mobile-replan-slot",
        "mobile-dock",
    ):
        assert f'id="{element_id}"' in html
    assert html.count('id="change-plan-panel"') == 1
    assert html.count('id="change-plan-dialog"') == 1
    assert "vayca-responsive-itinerary" not in html
    assert "Barcelona" not in html


def test_itinerary_shell_keeps_real_editor_assets_and_responsive_state_seam() -> None:
    html = (STATIC / "index.html").read_text()
    editor = (STATIC / "editor.js").read_text()
    css = (STATIC / "style.css").read_text()

    assert "/itinerary/assets/style.css" in html
    assert "/itinerary/assets/editor.js" in html
    assert "let activeSection = 'plan'" in editor
    assert "function placeReplanComposer()" in editor
    assert "mobileSlot.append(panel)" in editor
    assert "desktopSlot.append(panel)" in editor
    assert "function renderTravelerContext()" in editor
    assert "async function appendPrivateTripCover()" in editor
    assert "photo_available" in editor
    assert "A day that fits you" in editor
    assert "function todaySummary(" in editor
    assert "function renderLiveFlightStatus()" in editor
    assert "function setReplanPrompt(" in editor
    assert "data-replan-prompt" in html
    assert "Something fun nearby" in html
    assert "appendPrivatePhoto" in editor
    assert "/itinerary/api/items/" in editor and "+ '/photo'" in editor
    assert ".plan-photo" in css
    assert ".trip-cover" in css
    assert "Today at a glance" in html
    assert "@media (max-width: 959px)" in css
    assert "@media (min-width: 960px)" in css
    assert "visualViewport" in editor


def test_itinerary_service_worker_invalidates_cached_shell_assets() -> None:
    worker = (STATIC / "sw.js").read_text()

    assert "vayca-itinerary-shell-v11" in worker
    assert "caches.delete(key)" in worker


def test_itinerary_shell_exposes_durable_sharing_and_invitation_landing() -> None:
    html = (STATIC / "index.html").read_text()
    editor = (STATIC / "editor.js").read_text()

    for element_id in (
        "invitation-panel",
        "share-audience-link",
        "share-audience-person",
        "share-audience-group",
        "share-access-view",
        "share-access-edit",
        "share-lifetime",
        "create-share-link",
        "share-list-items",
        "preserve-private-link",
        "reset-private-links",
        "copy-private-link",
    ):
        assert f'id="{element_id}"' in html
    assert "Anyone with the link" in html
    assert "One person" in html
    assert "Whole group" in html
    assert "Up to 100 verified VAYCA recipients" in html
    assert "accept trip TOKEN" in html
    assert "Authorization: 'Bearer invite:'" in editor
    assert "/itinerary/api/invitation" in editor
    assert "expires_in_seconds" in editor
    assert "rotate" in editor
    assert "api('/shares'" in editor
    assert "api('/shares/'" in editor
