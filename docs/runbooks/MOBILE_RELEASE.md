# Mobile release

Native permission strings, Expo plugins, bundle identifiers, and runtime policy live in `apps/mobile/app.json` and `apps/mobile/eas.json`.

```bash
pnpm --filter @vayca/mobile typecheck
pnpm --filter @vayca/mobile build
eas build --profile development --platform ios
eas build --profile preview --platform all
eas build --profile production --platform all
eas submit --profile production --platform ios
```

The EAS project ID and Apple/Google account values must be supplied before a real build. Native permission/config/plugin changes require a new binary. Compatible JavaScript/assets can use EAS Update on separate development, preview, and production channels.
