# Itinerary UI workstream

Own itinerary presentation and interaction surfaces: `apps/mobile` and the existing
responsive editor under `services/vayca-agent/src/vayca_agent/static/itinerary` plus their
focused tests/screenshot checks.

Start by tracing the current data shape and UI event path. Reuse existing itinerary and
replan endpoints, IDs, revisions, provenance, and design tokens. Keep mobile-first behavior,
responsive desktop preview, accessibility, loading/error/unknown states, and explicit
accept/change/substitute controls intact.

May modify: presentation code, components, styles, and focused UI tests/docs. Avoid:
rewriting planner algorithms, changing provider architecture, adding a separate `apps/web`,
or changing database/schema contracts without an agreed dependency.

Run the smallest relevant TypeScript tests/typecheck/build and inspect the Expo or browser
preview for visual changes. Report shared contract assumptions and any required planner
dependency. Do not merge, rebase, switch another worktree, or automatically integrate a
different branch.
