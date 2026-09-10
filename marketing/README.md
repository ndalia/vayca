# VAYCA marketing site

This is a static marketing site. It does not contain or expose the VAYCA mobile product, API, or trip data.

## Preview

```bash
cd marketing
python3 -m http.server 4173
```

Open `http://localhost:4173`.

## Deploy with Cloud Run

The marketing page is bundled into the VAYCA agent image and served by the same Cloud Run service
as the protected `/admin` dashboard. Use the root deployment instructions in `docs/VAYCA_CLOUD_RUN.md`.

The beta contact inbox is `withvayca@gmail.com`.

The footer Admin link redirects to the protected Cloud Run cost dashboard at
`https://vayca-agent-1040240521852.us-west1.run.app/admin`.

## Hero image

`assets/hero-train.jpg` was generated for VAYCA with OpenAI's built-in image generation tool. It contains no private product or customer media.
