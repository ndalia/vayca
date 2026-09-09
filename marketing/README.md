# VAYCA marketing site

This is a static marketing site. It does not contain or expose the VAYCA mobile product, API, or trip data.

## Preview

```bash
cd marketing
python3 -m http.server 4173
```

Open `http://localhost:4173`.

## Deploy to Vercel

Create a Vercel project from this repository and set **Root Directory** to `marketing`. Leave the framework preset as **Other** and the build command empty.

The beta contact inbox is `withvayca@gmail.com`.

## Hero image

`assets/hero-train.jpg` was generated for VAYCA with OpenAI's built-in image generation tool. It contains no private product or customer media.
