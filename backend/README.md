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

Build or serve Eleventy with `PHRASE_API_URL=http://127.0.0.1:8000`. The local
API allows the default Eleventy development origins on port 8080.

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

Raw client IP addresses are stored with vote rows to enforce one vote per IP
and item. Keep database access restricted to the API and authorized operators.
The API does not return stored IP addresses. The frontend contains a visible
feature-specific privacy notice.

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
tokens for state-changing admin actions.
