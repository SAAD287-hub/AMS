# Server configuration

AMS uses PostgreSQL everywhere. Configure each setting directly; the application
does not select settings based on a development/production mode.

## Backend

Copy `.env.example` to `.env` in the backend root, or supply the same values as
process environment variables (process values take precedence). Replace the
placeholder secret, database credentials and domains. Keep `DEBUG=False` for
the deployed application. `COOKIE_SECURE=True` requires browser access over
HTTPS and applies to JWT, session and CSRF cookies.

`ALLOWED_HOSTS` contains hostnames, without schemes. `FRONTEND_URL`,
`CORS_ALLOWED_ORIGINS` and `CSRF_TRUSTED_ORIGINS` use full origins with schemes
and any nonstandard ports. Multiple hosts/origins are comma-separated.

Provision PostgreSQL and install the pgvector server extension for its major
version. Create the AMS database and role, then enable `vector` in that
database as an administrator before migrations. pgvector is required by an
existing migration even when semantic search is disabled. The application
role needs schema/migration rights; it does not need to be a superuser.

For the server move, restore the existing PostgreSQL data with the operator's
normal backup/restore tooling and copy the existing `media/` directory. Retain
the current `SECRET_KEY` if existing signed tokens should stay valid. The
local database created during setup is empty and is not a production backup.

Install Python dependencies from `requirements.lock.txt`, then run:

```text
python manage.py check --database default
python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py check --deploy
```

Serve `ams.wsgi:application` with the server's WSGI host. The existing Windows
workflow uses Waitress and NSSM; `waitress` is installed separately by that
workflow. Configure the web server/reverse proxy for HTTPS, collected static
files (`staticfiles/`, URL `/static/`) and user uploads (`media/`, URL `/media/`).
Django's local file-serving helpers do not serve those paths with `DEBUG=False`.

Do not serve `media/inspection_docs/` from the web server: deny that path
(for example, return 404 for `/media/inspection_docs/`). Inspection documents
(contracts, signed certificates) are downloaded only through the API at
`/api/inventory/inspections/<id>/documents/<document>/download/`, which checks
the login and the user's department scope. New uploads are stored under random
names; files uploaded before this change keep their original names on disk, so
the deny rule is what protects them.
Back up PostgreSQL and uploaded files using the server's operational tooling.

Optional assistant, serial extraction and semantic search settings are included
in `.env.example`; leave keys blank for features that are not being configured.
Do not change `EMBEDDING_DIM` without migrating the vector column to match.

The included GitHub workflow writes `.env` from repository secrets. If reusing
it, set its domains, database and secret values for the new server. HTTPS-only
cookies and the frontend URL as the default trusted CSRF origin apply even
when those optional settings are omitted. Optional integration values must
also be supplied if those features are needed.

## Frontend

Use `frontend/.env.example` as the reference for `frontend/.env.local`. Set the
public backend URL and, when used, the external copilot URL before running
`npm ci` and `npm run build`. Run the built application with `npm run start`.
The backend must also be reachable from the Next.js server for auth checks.

`NEXT_PUBLIC_*` values are included in the browser bundle during the build;
rebuild when changing them. Groq and Google Translate keys are server-only
runtime values and must not use the `NEXT_PUBLIC_` prefix. The external copilot
is a separate service, not included in these two project folders.

Next.js still uses its standard internal `NODE_ENV` for `next dev`, `next build`
and `next start`; there are no custom application branches based on that value.
The existing frontend workflow writes the backend URL from repository secrets;
include the copilot and optional voice values when configuring that workflow.

## Security and provider changes (30 October 2026)

Use Python 3.13 and install `requirements.lock.txt` for the audited dependency
set. `requirements.txt` records the direct requirements; regenerate the lock
with `uv pip compile requirements.txt -o requirements.lock.txt` when updating.
For regression tests install `requirements-dev.txt`, then run
`python manage.py test --keepdb --noinput` against a dedicated local database.

Run migrations for `user_management.0010_voiceusage`. Voice quotas are enforced
in PostgreSQL across Next.js/Django workers; `VOICE_MINUTE_LIMIT` and
`VOICE_DAILY_LIMIT` default to 20 and 200 per user. Chat and voice require the
user's chatbot preference to be enabled. The internal assistant reads allowed
inventory API resources with that user's existing permissions and location
scope; it has no SQL tools or direct database connection.

Cookie-authenticated writes, login and refresh now require CSRF validation.
The browser gets a masked token from `/auth/cookie/csrf/` and sends
`X-CSRFToken`. Explicit bearer clients retain their existing contract. Access
tokens last 15 minutes, the frontend refreshes expired sessions, and logout
blacklists the presented refresh token. Already issued access tokens remain
valid until expiry (including older tokens issued before this rollout).

For separate trusted UI/API subdomains, configure `COOKIE_DOMAIN` to their
shared parent, e.g. `.example.com`; use an empty value when they share one host.
Set exact CORS and CSRF trusted origins. Enable `SECURE_SSL_REDIRECT` and HSTS
for HTTPS. Enable `TRUST_PROXY_HTTPS_HEADER` only when a trusted reverse proxy
overwrites `X-Forwarded-Proto` and direct untrusted access is blocked. Review
subdomain ownership before sharing authentication cookies. Keep the requested
local `admin/admin` account out of deployment.

If reusing the Windows workflow, set the new COOKIE_DOMAIN and HTTPS settings
as repository secrets. Its loopback health probe must match the server's
HTTPS/allowed-host configuration when redirects are enabled. This workflow
has not been executed during local remediation.

### Optional semantic index worker

Item saves update keyword search immediately and no longer wait for an
embedding provider. When `ITEM_SEARCH_HYBRID_ENABLED=True`, schedule this
command every minute using the server's scheduler (Task Scheduler, cron or a
service timer), from the backend directory with its environment loaded:

```text
python manage.py backfill_item_embeddings --batch-size 50
```

It skips unchanged indexed items, retries failed/missing vectors and takes a
PostgreSQL advisory lock so overlapping scheduled runs do not duplicate work.
Provider calls happen outside row locks; results are discarded if the item
changed meanwhile. Semantic results catch up on the next run. Keyword search
continues working when the worker or provider is unavailable. Run `--force`
after changing embedding models, retaining the configured vector dimension.

### Document serial extraction API

Text/pasted serial previews still return their normal response immediately.
PDF/image/DOCX previews now submit extraction without holding a web worker in
a polling loop. A processing response is HTTP 202 with `extraction_ticket`
and `Retry-After: 2`. Repost to the same preview endpoint after that delay,
using the same item/store/certificate context and the ticket instead of the
file. Repeat while 202; stop when the existing HTTP 200 preview is returned
or an error occurs. Tickets are signed, bound to the user, and expire after
10 minutes. Polls recheck current permissions and custody. Client requests
must carry CSRF headers. Preview never writes serial assignments; the separate
apply endpoint retains its validation and transaction rules. Submission calls
have individual 10-second network timeouts; provider completion runs remotely.
Any external client of the binary preview API must adopt this 202 contract.

Stock-entry lists now use `/api/inventory/stock-entries/movements/`, paginating
12 movements while keeping linked issue/receipt rows together. The original
stock-entry API remains available. Source inventory loads by store, and batches
and instances load by selected item. Notification summaries include `alerts`
so each background polling cycle requires one request; the alerts endpoint
remains available for existing consumers.

## Security remediation, phase 2 (December 2026)

Run `python manage.py migrate` for `inventory.0079`, `inventory.0080` and
`user_management.0013`. `inventory.0080` adds CHECK constraints (status and
type values, inspection quantities, depreciation dates, fixed-asset targets).
Its first step only reads: if existing rows break a rule, the migration stops
and lists the table, rule and row ids, and nothing is changed. Correct those
rows by hand and run `migrate` again. History links (movement history, stock
allocations and balances) are now PROTECT, so deleting an item, unit, batch or
location that has history is refused instead of erasing it. The admin shows
stock entries, balances and allocations read-only.

The assistant is enabled per user by an administrator (user management);
users can switch it off themselves. `AI_CHAT_DAILY_LIMIT` (default 200) caps
chat requests per user per day across all workers.

`provision_production_roles.py` requires `AMS_DEFAULT_USER_PASSWORD` (no
default; the old shared default is refused) and no longer prints it. Ask
each new user to change it from the profile menu at first sign-in.

### Recommended server changes, not applied (audit M-20, M-21)

These change the production host or database, so they are left to the
operator:

- Bind Waitress to `127.0.0.1:8000` instead of `0.0.0.0:8000` and reach it
  only through the HTTPS proxy; firewall port 8000.
- In `.github/workflows/deploy.yml`: run the test suite before stopping the
  service; build into a new folder and swap only after a successful build;
  take a `pg_dump` before `migrate`; stop only the `AMSBackend` service
  rather than `taskkill /IM python.exe` (which ends every Python process);
  check which branch should trigger deployment (the workflow names `master`,
  the default branch is `main`).
- Use two PostgreSQL roles: an owner role that runs migrations, and a
  runtime role for the application without DDL rights and with
  `REVOKE DELETE, TRUNCATE` on `audit_auditevent`, `audit_auditchange` and
  `inventory_movementhistory`. Keep UPDATE: deleting a user clears the actor
  link on audit events, and cancelling a receipt detaches removed units from
  their movement rows. Set the runtime role in `.env` and use the owner role
  only for `migrate`.

## Security remediation, phase 3 (December 2026)

Migration `inventory.0081_case_insensitive_uniqueness` makes serial
numbers, contract numbers, location, tag and vendor names unique regardless
of letter case, and top-level category names unique. It first looks for
rows that differ only by case; if it finds any it stops with their ids and
changes nothing. Rename those rows and run `migrate` again.

New settings, all optional:

- Backend `CACHE_BACKEND`: `locmem` (default, one process) or `database`
  (several workers share throttle counts; run `manage.py createcachetable`
  once).
- Frontend `APP_ORIGIN`: the public origin of the app, for the voice
  routes' origin check behind a TLS proxy.
- Frontend `NEXT_PUBLIC_COPILOT_IFRAME_BRIDGE`: leave `false`. The external
  copilot iframe is no longer mounted, and the message bridge to it is off
  unless this is `true` and `NEXT_PUBLIC_COPILOT_URL` is set.

`populate_demo_via_api` refuses to run when `DEBUG` is off unless `--force`
is given; demo users share one known password.

When deploying: schedule `manage.py flushexpiredtokens` daily so the
refresh-token tables do not grow without bound.
