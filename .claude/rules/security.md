# Security rules

## Network exposure (LAN only)
- Compose publishes exactly one port, bound to the host LAN IP: `"${LAN_BIND_IP}:${APP_PORT}:8080"`.
  For Windows dev, the default `LAN_BIND_IP=127.0.0.1`. Never publish on `0.0.0.0` in docs or examples.
- App middleware rejects any client IP outside RFC1918, loopback, or link-local (`403`).
  This is defense-in-depth only (Docker NAT can mask client IPs), not the primary control.
- No router port forwarding, UPnP, or tunnels. noVNC/websockify and Xvfb listen on **container
  localhost only**, and are reachable solely through the app's authenticated `/captcha/*` proxy.
- The Chromium of `SCRAPE_UNAUTOMATED_SOURCES` has an unauthenticated CDP debugging port on
  127.0.0.1 while it runs: any local process could drive it and read its cookies. Acceptable in
  the single-purpose container; on a dev machine it is exposed to other local processes.
- Container does not need inbound access to anything else. Outbound: target sites, Nominatim,
  OSM tiles (fetched by the browser client), Discord webhook.

## Authentication
- HTTP Basic auth on **all** routes except `GET /health`. Credentials come from `.env`
  (`APP_USER`, `APP_PASSWORD`). Compare with `secrets.compare_digest`.
- The app refuses to start if `APP_PASSWORD` is unset or shorter than 12 chars.
- State-changing routes (POST/PUT/DELETE) also require a same-origin check (Origin/Referer header).

## Secrets
- All secrets live in `.env` (gitignored). `.env.example` is committed, with placeholder values only.
- Secrets: `APP_PASSWORD`, `DISCORD_WEBHOOK_URL`. Never log them, and never echo them in errors or the UI.
  On servers prefer `APP_PASSWORD_FILE` / `DISCORD_WEBHOOK_URL_FILE` (0400 files mounted read-only at
  `/run/secrets`): `/proc/<pid>/environ` keeps the start environment, which the browser's uid can read.
- Browser profiles (`data/browser/`) contain cookies, so treat them as secrets (gitignored, not baked into the image).

## Input handling
- All SQL parameterized. Polygon input validated: valid GeoJSON Polygon, 3–200 vertices, coords within
  the Lithuania bbox, closed ring, no self-intersection check required (but reject NaN/inf).
- Escape all scraped text before inserting into the DOM (`textContent`, never `innerHTML` with scraped data).
  Listing URLs are rendered only if they start with `https://` and the host matches the source's domain.
- OSM tiles: `https://tile.openstreetmap.org/{z}/{x}/{y}.png` with Leaflet `referrerPolicy:
  "strict-origin-when-cross-origin"` on the tile layer only. OSM's tile policy blocks requests
  without a Referer (403), and the page-wide `no-referrer` would otherwise strip it.
- Strict Content-Security-Policy: `default-src 'self'; img-src 'self' https://tile.openstreetmap.org data:;
  connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'`. Plus `X-Content-Type-Options`,
  `Referrer-Policy: no-referrer`, `X-Frame-Options: SAMEORIGIN`.

## Container hardening
- Run as a non-root user (`pwuser` from the Playwright image, or a dedicated UID). Configurable `PUID/PGID`
  for Unraid (default 99/100).
- `security_opt: [no-new-privileges:true]`, `cap_drop: [ALL]`. `init: true`. `shm_size: 1gb` for Chromium.
- Only `/app/data` is a writable volume. Image contains no secrets, no `.env`, no `.git`.
- Healthcheck uses `GET /health`.
- Pin base image tag + Python deps. Run `pip-audit` (via `uvx`) at the final gate.

## Review gates
- `ecc:security-reviewer` runs at M1 (auth/network), M5 (noVNC proxy), and M10 (full).
- Any HIGH finding blocks the gate.
