# Mobile surface instructions

`apps/mobile` is the Expo Router native/photo-discovery surface. Keep it mobile-first,
tenant/user/trip scoped, and compatible with the existing paper/navy/cobalt/sand design
system. Expo web export is a verification preview, not a new web product.

Own mobile screens, components, native integrations, and their focused tests. Reuse
`packages/domain`, `packages/contracts`, and `packages/design-tokens`; do not create a
second planner, API, persistence layer, or provider client in the app. Do not change
`services/vayca-agent` planning/provider behavior or database migrations from this
directory unless the assigned task explicitly owns a reviewed cross-boundary contract.

Use the smallest relevant checks:

- `pnpm --filter @vayca/mobile typecheck`
- `pnpm --filter @vayca/mobile test`
- `pnpm --filter @vayca/mobile build` for export/build changes

For visual changes, inspect the Expo preview or native screenshot and report when device
verification is unavailable. Keep shared-contract edits explicit in the final summary.
