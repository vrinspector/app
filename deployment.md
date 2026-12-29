# VR Inspector - Server settings

> **Deployment is switched off.** No deployment to staging or production happens from this repository until release gate RG-1 evidence is recorded (PRD v2.63 §8); it is re-established deliberately at RG-3 (REBUILD_PLAN.md session rules 5 and 9). All deploys are owner actions. The deploy workflows in `.github/workflows/` are disabled and stay that way until then.

This page lists every setting a VR Inspector server reads, with placeholders only. Real values are entered on the server (or in a secrets store) at RG-3 and are **never committed**: not here, not in `.env`, not in a workflow.

The open-source template's own deployment notes (FastAPI Cloud, first superuser, `SECRET_KEY`) no longer apply: identity is Auth0 and there is no local user table. `deployment-docker-compose.md` keeps the template's Docker Compose notes for reference.

## What kind of server it is

| Setting | Values | Notes |
|---|---|---|
| `ENVIRONMENT` | `local`, `preview`, `staging`, `production` | **Required on every server; no default.** `local` is a developer machine or CI and is what `FASTAPI_ENV=development` means when `ENVIRONMENT` is not set. A server that does not say what it is refuses to start. |
| `FASTAPI_ENV` | `development` or unset | Local machines only. Set together with `ENVIRONMENT=preview`, `staging` or `production`, the server refuses to start. |

## Start-up refusals (increment 28)

A server other than `local` checks its settings before it starts and refuses, with a plain message, when:

- `ENVIRONMENT` is missing, or `FASTAPI_ENV=development` is set on a deployed server;
- any of `FRONTEND_HOST`, `APP_PUBLIC_URL`, `AWS_REGION`, `SMTP_HOST`, `EMAILS_FROM_EMAIL` is not set (these have defaults only on a local machine), or `S3_BUCKET` is not set (no default anywhere);
- a value is still a placeholder (`changethis`, `example…`) in `AUTH0_DOMAIN`, `AUTH0_API_AUDIENCE`, `S3_BUCKET`, `EMAILS_FROM_EMAIL`, `FRONTEND_HOST`, `APP_PUBLIC_URL`, or the database password is `changethis`;
- `FRONTEND_HOST` or `APP_PUBLIC_URL` is not a public `https://` address (signing links are sent from `APP_PUBLIC_URL`).

A **preview** also refuses to start when:

- `OPERATIONAL_DATABASE_HOSTS` or `OPERATIONAL_AUTH0_DOMAINS` is empty (it must be told what the operational ones are, so it can stay away from them);
- its database host is one of `OPERATIONAL_DATABASE_HOSTS`, its bucket is one of `OPERATIONAL_S3_BUCKETS` or the current app's staging bucket `vrinspector-files` (always on the list), its Auth0 tenant is one of `OPERATIONAL_AUTH0_DOMAINS`, or its API audience is one of `OPERATIONAL_AUTH0_AUDIENCES` (compared without regard to case or a trailing `/`).

On a preview, email goes **only** to the addresses on `PREVIEW_EMAIL_ALLOWLIST`; every other email is written to the send log as `skipped` ("Preview server: not an approved test address") and never sent. The list is checked again at the moment of sending. An empty list means the preview sends no email.

The tests for every refusal are in `backend/tests/core/test_config.py` and `backend/tests/core/test_email.py`.

## Settings

Placeholders are in angle brackets. "Required" means required on a deployed server (preview, staging, production).

### Server and identity

| Setting | Placeholder / default | Required | Purpose |
|---|---|---|---|
| `PROJECT_NAME` | `VR Inspector` | yes | Name in the API docs and emails |
| `DOMAIN` | `<app domain>` | yes (Compose) | Host name the proxy routes; `compose.deploy.yml` sets `FRONTEND_HOST=https://${DOMAIN}` |
| `FRONTEND_HOST` | `https://<app domain>` | yes | Allowed browser origin (CORS) |
| `APP_PUBLIC_URL` | `https://<app domain>` | yes | Address used in links inside emails, including signing links |
| `SENTRY_DSN` | `<sentry dsn>` | no | Error reports; off on local machines. Signing tokens are removed from every event before it leaves the server |
| `AUTH0_DOMAIN` | `<tenant>.us.auth0.com` | yes | Auth0 tenant; access tokens are checked against its JWKS |
| `AUTH0_API_AUDIENCE` | `https://<api identifier>` | yes | Audience of access tokens |
| `AUTH0_ISSUER` | `https://<custom domain>/` | no | Only for an Auth0 custom domain |
| `AUTH0_EMAIL_CLAIM` | `https://vrinspector.com/email` | no | Claim the Auth0 Action writes the email to (`email_verified` in the same namespace; see `development.md`) |
| `AUTH0_USERINFO_FALLBACK` | `true` | no | Look the email up at `/userinfo` when the token has none |
| `AUTH0_JWKS_CACHE_SECONDS`, `AUTH0_ALGORITHMS` | `3600`, `["RS256"]` | no | Token checking |

### Database

| Setting | Placeholder / default | Required | Purpose |
|---|---|---|---|
| `DATABASE_URL` | `postgresql://<user>:<password>@<host>:5432/<db>` | yes | The app's PostgreSQL database. In `compose.yml` it is built from `POSTGRES_PASSWORD` and the `db` container; an RDS address is set here at RG-3 |
| `POSTGRES_PASSWORD` | `<database password>` | yes (Compose) | Password of the Compose `db` container |

Before any migration on a real database, run the read-only preflight in `docs/DATABASE_REHEARSAL.md`.

### Files (S3 only)

| Setting | Placeholder / default | Required | Purpose |
|---|---|---|---|
| `S3_BUCKET` | `<bucket name>` | yes, everywhere | The only file store. No default |
| `AWS_REGION` | `<region>` (local default `us-east-1`) | yes | Bucket region |
| `S3_PRESIGN_PUT_SECONDS`, `S3_PRESIGN_GET_SECONDS` | `600`, `3600` | no | Upload / view link lifetimes |
| `PHOTO_MAX_BYTES` | `31457280` | no | Largest photo accepted as evidence |

AWS credentials come from the server's instance role and are never set here.

### Email (AWS SES over SMTP)

| Setting | Placeholder / default | Required | Purpose |
|---|---|---|---|
| `SMTP_HOST` | `email-smtp.<region>.amazonaws.com` | yes | SMTP server |
| `SMTP_PORT`, `SMTP_TLS`, `SMTP_SSL` | `587`, `true`, `false` | no | Connection (STARTTLS on 587) |
| `SMTP_USER`, `SMTP_PASSWORD` | `<SES SMTP user>`, `<SES SMTP password>` | for SES | SES SMTP credentials (secret) |
| `SMTP_TIMEOUT_SECONDS` | `10` | no | |
| `EMAILS_FROM_EMAIL` | `<noreply@verified domain>` | yes | Sender, on the SES-verified domain |
| `EMAILS_FROM_NAME`, `EMAILS_REPLY_TO` | `VR Inspector`, `<support inbox>` | no | |
| `SES_CONFIGURATION_SET` | `<configuration set>` | no | Bounce / complaint tracking |
| `INVITE_RESEND_COOLDOWN_SECONDS` | `60` | no | |

### Preview servers only

| Setting | Placeholder | Required | Purpose |
|---|---|---|---|
| `OPERATIONAL_DATABASE_HOSTS` | `<staging db host>, <production db host>` | yes (preview) | Database hosts a preview must never use |
| `OPERATIONAL_AUTH0_DOMAINS` | `<staging tenant>, <production tenant>` | yes (preview) | Auth0 tenants a preview must never use |
| `OPERATIONAL_S3_BUCKETS` | `<staging bucket>, <production bucket>` | no | Added to the built-in `vrinspector-files` |
| `OPERATIONAL_AUTH0_AUDIENCES` | `<staging audience>, <production audience>` | no | API audiences a preview must never use |
| `PREVIEW_EMAIL_ALLOWLIST` | `<tester@domain>, @<test domain>` | no | The only addresses a preview emails; `@domain` allows a whole domain |

Lists are comma-separated.

### Signing links, packs and reminders

| Setting | Default | Purpose |
|---|---|---|
| `SIGN_LINK_DAYS` | `14` | How long a signing link works |
| `SIGN_REMINDER_COOLDOWN_SECONDS` | `60` | |
| `SIGN_REMINDER_AFTER_DAYS`, `SIGN_REMINDER_MAX` | `3`, `2` | Automatic reminders (`python -m app.sign_reminders`, scheduled at RG-3) |
| `ITP_PACK_AUTOREGENERATE` | `true` | Render the sign-off pack after every signature |
| `ITP_STARTER_LIBRARY` | `true` | Seed the starter ITP templates |

### AI and the public ITP generator

| Setting | Placeholder / default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | `<api key>` (secret) | Without it every AI button is hidden |
| `AI_MODEL` | `claude-haiku-5-5` | Owner decision 2026-11-13 |
| `ANTHROPIC_API_URL`, `AI_TIMEOUT_SECONDS`, `AI_IMAGE_MAX_EDGE`, `AI_DAILY_LIMIT_PER_USER`, `AI_MAX_TRANSCRIPT_CHARS`, `AI_IMPORT_TIMEOUT_SECONDS`, `AI_IMPORT_MAX_FILES`, `AI_IMPORT_MAX_BYTES`, `AI_REPORT_MAX_FINDINGS` | see `backend/app/core/config.py` | Limits and timeouts |
| `PUBLIC_ITP_ENABLED` | `true` | Public generator (needs the API key too) |
| `PUBLIC_ITP_IP_SALT` | `<random secret>` (secret) | Key for hashing visitor addresses |
| `PUBLIC_ITP_TRUSTED_PROXY_HOPS` | `0` (`1` behind the proxy) | |
| `PUBLIC_ITP_PER_IP_HOURLY`, `PUBLIC_ITP_PER_IP_DAILY`, `PUBLIC_ITP_GLOBAL_DAILY`, `PUBLIC_ITP_MIN_SCOPE_CHARS`, `PUBLIC_ITP_MAX_SCOPE_CHARS`, `PUBLIC_ITP_TIMEOUT_SECONDS`, `PUBLIC_ITP_KEEP_DAYS` | `3`, `10`, `25`, `20`, `2000`, `90`, `30` | Limits |

### Weather

`WEATHER_GEOCODING_URL`, `WEATHER_FORECAST_URL`, `WEATHER_TIMEOUT_SECONDS`, `WEATHER_CACHE_SECONDS`: Open-Meteo, no key; defaults are fine.

### Frontend (build time)

| Setting | Placeholder | Purpose |
|---|---|---|
| `VITE_AUTH0_DOMAIN` | `<tenant>.us.auth0.com` | Auth0 tenant of the web app |
| `VITE_AUTH0_CLIENT_ID` | `<spa client id>` | Auth0 application |
| `VITE_AUTH0_AUDIENCE` | `https://<api identifier>` | Same as `AUTH0_API_AUDIENCE` |
| `VITE_API_URL` | `https://<app domain>` | API address (empty: same origin) |
| `VITE_POWERSYNC_URL` | `https://sync.<app domain>` | Offline sync service |

### Offline sync service (PowerSync)

`PS_DATA_SOURCE_URI`, `PS_STORAGE_URI`, `PS_AUTH0_JWKS_URI`, `PS_AUTH0_AUDIENCE` and the other `PS_*` values: see `powersync/README.md`. The production service is set up by the owner at RG-3.

## Logs, error reports and the database admin page

- **Signing-link tokens** (`/sign/<token>`) are replaced by `[redacted]` in every log line the API writes (including the access log) and in every Sentry event (URL, transaction, breadcrumbs, messages). The proxy's access log is JSON without the request path. Signing pages and their API answers carry `Referrer-Policy: no-referrer` and `Cache-Control: no-store`, so the token is not passed on to S3 or anyone else when the page opens a photo.
- **Adminer** (database admin page) is not part of any server. It runs only on a developer's machine from `compose.override.yml`, listening on `127.0.0.1:8080`. The proxy has no route to it.
