# Security policy

## Reporting a vulnerability

Please report it **privately**: open the repository's **Security** tab and choose
**Report a vulnerability** (GitHub private vulnerability reporting). Do not open a public issue
and do not post exploit details. You will get an answer within about a week; this is a
volunteer-maintained personal project.

Only the **latest release** (and `master`) receives fixes.

## What this project is, and is not

Mapper is a **LAN-only, single-user** tool. It is designed to run on a home network or NAS behind
a router, never on the open internet:

- HTTP Basic authentication on every route (except `/health` and the one-time CAPTCHA solve link),
  a client-IP filter that only admits private networks, Host and Origin checks, a strict
  Content-Security-Policy, and a failed-login lockout.
- The container runs as a non-root user with a read-only filesystem, no capabilities and
  `no-new-privileges`, and publishes a single port bound to one host IP.
- Secrets live in `.env` or in secret files, never in the image or the repository.

Reports are in scope when they break one of those promises (authentication or origin checks
bypassed, secret disclosure, injection, container escape through the app, a CAPTCHA solve link
that works without its token). Exposing the port to the internet, a weak password, or an
unprotected Discord channel (the solve link is posted there) are deployment mistakes, not
vulnerabilities; see `docs/DEPLOYMENT.md` and `.claude/rules/security.md`.

## If you run it

- Use a long random `APP_PASSWORD` (at least 12 characters is enforced).
- Keep `LAN_BIND_IP` on a LAN address; never publish the port on a router.
- Treat `data/browser/` (browser profiles with cookies) and the Discord webhook URL as secrets.
- Update regularly: Dependabot keeps dependencies and the base image current in this repository.
