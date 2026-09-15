"""Contract checks for the traveler-facing responsive itinerary shell."""

from pathlib import Path

STATIC = Path(__file__).parents[1] / "src" / "vayca_agent" / "static" / "itinerary"


def test_itinerary_shell_uses_one_shared_replan_panel() -> None:
    html = (STATIC / "index.html").read_text()

    for element_id in (
        "trip-tabs",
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
    assert "@media (max-width: 959px)" in css
    assert "@media (min-width: 960px)" in css
    assert "visualViewport" in editor


def test_itinerary_service_worker_invalidates_cached_shell_assets() -> None:
    worker = (STATIC / "sw.js").read_text()

    assert "vayca-itinerary-shell-v3" in worker
    assert "caches.delete(key)" in worker
