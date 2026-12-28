# Phrase database backend

The FastAPI service lives on DigitalOcean and connects to a DigitalOcean
Managed MySQL database. The existing Eleventy site remains the static frontend;
its database-backed catalog is a preview at `/phrase-database-draft/`.

## Local development

From the repository root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
```

Start the API from the `backend` directory:

```sh
cd backend
../.venv/bin/python -m app.init_db
../.venv/bin/python -m app.import_data
../.venv/bin/python -m uvicorn app.main:app --reload --port 8000
```

The default development database is `backend/copsplaining-local.db`. To fetch
and store YouTube comments during import, set `YOUTUBE_API_KEY` in the server
environment and add `--fetch-comments` to the import command. This makes
YouTube Data API requests for every approved video and may consume quota.
Comments are fetched once per video, up to 500 per video; an administrator can
retry videos whose initial fetch failed.

Build or serve Eleventy with `PHRASE_API_URL=http://localhost:8000`. The local
API allows the default Eleventy development origin on port 8080. Keep the
frontend and API on `localhost` (not a mix of `localhost` and `127.0.0.1`) so
the development session cookie is sent consistently.

## Database and credentials

`app/config.py` contains non-secret defaults. Supply production values through
DigitalOcean App Platform runtime environment variables; do not commit
credentials or put them in generated frontend HTML:

- `APP_ENV=production`
- `DATABASE_URL=mysql+pymysql://USER:PASSWORD@HOST:25060/DATABASE?charset=utf8mb4`
- `DATABASE_SSL_CA`: path to the trusted CA certificate, or the PEM certificate
  contents supplied by the platform
- `SESSION_SECRET`: a long random value used to sign the administrator session
- `ADMIN_USERNAME` and `ADMIN_PASSWORD_HASH`: one admin account; create the
  Argon2 hash with `python -m app.make_admin_hash`
- `YOUTUBE_API_KEY`: server-side Google API key, restricted to YouTube Data API
  v3 and the narrowest available server-side restrictions
- `ALLOWED_ORIGINS`: comma-separated exact Eleventy site origins, without paths
- `TRUST_PROXY_HEADERS`: leave `false` unless the deployed proxy is verified to
  overwrite or safely append a trusted client IP to `X-Forwarded-For`
- `AUTH_BASE_URL`: public API origin, used for fixed OAuth callback URLs
- `FRONTEND_BASE_URL`: exact HTTPS URL of `/phrase-database-draft/`, used for
  verification and reset links
- `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` and
  `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET`: optional OAuth credentials
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`,
  `SMTP_FROM_EMAIL`, and `SMTP_STARTTLS`: transactional email configuration

Register these callback URLs with Google and GitHub:

```text
https://YOUR-API-HOST/api/v1/auth/oauth/google/callback
https://YOUR-API-HOST/api/v1/auth/oauth/github/callback
```

For local OAuth, configure the matching `http://localhost:8000/api/v1/auth/oauth/google/callback`
or GitHub callback and set `AUTH_BASE_URL=http://localhost:8000`. Only providers
with complete client credentials are enabled. Email verification and password
reset require an SMTP service.

Votes are associated with verified user accounts, not IP addresses. Login and
other authentication-attempt records contain a raw IP and keyed email
fingerprint for 90 days. Exact-IP matches across multiple successful accounts
are shown to admins as review-only signals; they do not prove common ownership,
block voting, or merge accounts. Schedule the cleanup command below daily to
enforce retention during low-traffic periods.

For a new database, initialize tables and import the catalog from the repository
root (or a checkout containing the same source files):

```sh
cd backend
python -m app.init_db
python -m app.import_data
```

The optional comment fetch is deliberately separate from the catalog import.
The importer prints a source-only validation report with `--dry-run`.

## DigitalOcean deployment

Build the API image from the repository root so Docker can include the two
legacy source files used by the importer:

```sh
docker build -f backend/Dockerfile -t copsplaining-phrase-api .
```

Deploy that image as a DigitalOcean App Platform web service on port `8080`.
Set the health check path to `/api/v1/health`, configure the production
environment variables above, and restrict the Managed MySQL trusted sources
to the API service. Provide the database CA certificate as a runtime file or
PEM environment value; do not disable TLS certificate verification.

Connect the Eleventy frontend with `PHRASE_API_URL=https://YOUR-API-HOST` in the
Netlify build environment and set the matching exact frontend origins in
`ALLOWED_ORIGINS`. Keep this setting separate from the Google API key, which
must never be passed to the browser. If the existing Netlify site also uses a
browser-restricted Google API key, configure a separate key value for Netlify
and DigitalOcean even if both deployments use the `YOUTUBE_API_KEY` variable
name.

Before enabling voting in production, verify DigitalOcean's actual proxy-header
behavior. If the proxy does not replace any client-supplied
`X-Forwarded-For` value with a trusted address, keep
`TRUST_PROXY_HEADERS=false` and configure a trusted-proxy mechanism before
launch; do not trust arbitrary forwarded headers. Also set `PHRASE_API_URL`
for production Eleventy builds, since the production build intentionally has
no localhost fallback.

The service creates tables automatically only in development. Run
`python -m app.init_db` once against the production database before importing
content. `create_all` is an initial schema bootstrap, not a schema migration
system; use a planned migration before changing production tables.

The administrator console is served by the API at `/admin/`. It uses a
password-hashed login, a signed secure session cookie in production, and CSRF
tokens for state-changing admin actions. It also shows exact-IP account
signals to authorized admins.

## Existing database upgrade

Back up the existing database first. Apply
`migrations/001_account_voting_mysql.sql` once before starting the revised API.
It preserves previous vote totals as anonymous legacy votes and removes the IP
addresses previously attached to votes. Then run `python -m app.init_db` to
create any missing tables. For a new empty database, do not apply this
migration; use `app.init_db`.

Schedule this once-daily DigitalOcean cron command to remove login events older
than 90 days and expired verification/reset tokens:

```sh
python -m app.auth_maintenance
```

The API host should use a custom domain under the same site as the frontend
(for example, `api.copsplaining.org`) for reliable secure session cookies.
