# Local development

## Credential-free mobile demo

```bash
pnpm install
pnpm dev:demo
```

The API runs at `http://localhost:4000`; Expo runs the native mobile app. Scan its QR code with Expo Go, then tap “Try the Barcelona demo.” The API seeds Neha’s `tenant-neha`, `user-neha`, `profile-neha`, Barcelona/Lisbon drafts, Maya/Priya/Alex public trips, jobs, follows, and saves. The app falls back to the same fixtures if the API is offline.

## Optional dependencies

```bash
docker compose up -d postgres minio
pnpm --filter @vayca/db db:migrate
```

The current demo repository is intentionally in-memory; the migration and connection boundary are ready for the Drizzle repository pass.

## Useful checks

```bash
pnpm typecheck
pnpm test
pnpm --filter @vayca/mobile build
```

Use `EXPO_PUBLIC_API_URL` when a device cannot reach `localhost` (for example, use the host LAN address). Native photo-library access requires a development build. `pnpm --filter @vayca/mobile web` is only a browser QA preview; there is no separate web product.
