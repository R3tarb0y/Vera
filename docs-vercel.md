# Vera hosting runbook — Vercel + Neon Postgres

Scope: **hosting only**. This runbook describes the sanitized, Git-delivered
deployment path. It never requires uploading private data, and credentials
must never be pasted into chat, issues, commits or logs.

## Architecture

| Piece | Where | Notes |
|---|---|---|
| Static UI | Vercel static output (`static/`) | `vercel.json` sets `outputDirectory: "static"`. Only this directory is published from the repo root — no source, `data/`, `.git/` or private files are served. |
| API | Vercel Python function `api/index.py` | Thin WSGI shim around the existing `server.Handler`; no duplicated auth/routing logic. `/api/*` rewrites to it. |
| Database | Neon Postgres (`vera` DB) via pooled `DATABASE_URL` | The operator applies migrations separately. HTTP startup never runs schema changes, seed imports or AF backfills. |
| Local mode | `python server.py run` (loopback SQLite) | Unchanged. Set `VERA_DEPLOY_MODE=local` to force it. |

Cloud mode is enabled when `VERA_DEPLOY_MODE=cloud`, or automatically when
`DATABASE_URL` is set and `VERCEL=1`. In cloud mode the app **fails closed**:
without `DATABASE_URL` the service refuses to start — there is no ephemeral
SQLite fallback, ever.

## One-time setup (operator, from a trusted terminal)

1. **Neon** — create/use the `vera` database and copy its **pooled**
   connection string (host contains `-pooler`). Keep it in the password
   manager / Vercel secrets only.
2. **Vercel project `vera`** — set environment variables (Production +
   Preview as needed):
   - `DATABASE_URL` = pooled Neon connection string
   - `VERA_DEPLOY_MODE` = `cloud`
3. **Initialize a new database** from a trusted terminal using `VERA_DEPLOY_MODE=cloud python cloud_maintenance.py schema --apply` with DATABASE_URL already set securely. Back up first: this runs the existing schema routine including missing reference defaults and legacy field migration; no seed file is imported. Existing provisioned databases need no migration for this release. Never run this from a request. To reapply a stored AF profile only on a specific draft after operator review, run `VERA_DEPLOY_MODE=cloud python cloud_maintenance.py af --project-id ID --apply`. Take a database backup first. Project lists defer pricing until detail is opened.

   **Deploy** — push `main` (Vercel Git integration) or run
   `vercel deploy --prod` from the repo root with the project linked.
4. **Provision the first Master Admin** (only via a trusted local terminal
   that has the same `DATABASE_URL` — never over HTTP):

   ```bash
   export DATABASE_URL='postgresql://…-pooler…/vera?sslmode=require'
   export VERA_ADMIN_PASSWORD='…'   # chosen by the operator, ≥10 chars
   python server.py provision-admin --username <name>
   unset VERA_ADMIN_PASSWORD DATABASE_URL
   ```

   This refuses to run if any user already exists. Afterwards, log in at
   the deployed URL and create Admin accounts from Master Admin → Users.

## Supported in cloud

- Login/logout/sessions (Postgres-persisted, `Secure`+`HttpOnly` cookies)
- Projects CRUD, items, issues, review save/accept/acknowledge
- Rules, master references/rules, global issues (Master-gated writes)
- Users & audit log (Master only)
- Catalog eligibility, diagnostics, completion forms
- Pricelist **list/read** of already-imported rows (no import — see below)
- Draft QT export **gating** (409 until review accepted; full XLSX export
  itself works from Postgres data via `/tmp` scratch only)

## Explicitly NOT supported in cloud (returns `501 unsupported_in_cloud`)

These need the local writable filesystem and/or local OCR binaries, which
serverless hosting does not provide. They are blocked **before** auth so the
behaviour is explicit, never a silent ephemeral write:

- `POST /api/projects/{id}/upload`, `POST /api/projects/{id}/extract`
- `POST /api/pricelists/import`
- `GET /api/documents/{id}/file|page|page.png|tile.png|schedule|crop…`
- `GET /api/pricelists/{id}/file`

Use the local loopback server for drawing upload/OCR work. A future port
would need object storage (e.g. Vercel Blob/S3) + a job queue for OCR —
deliberately out of scope here.

## Security invariants

- `POST /api/auth/setup` always returns `403 setup_local_only` in cloud
  mode; first-admin creation is terminal-only (see above).
- Unauthenticated `/api/health` returns only `{status, time}`.
- No secret is ever echoed: health, errors and logs contain no
  `DATABASE_URL`, hostnames with credentials, passwords or tokens.
- psycopg prepared statements are disabled (`prepare_threshold=None`)
  because Neon transaction-mode pooling cannot reuse them.
- Static publishing is limited to `static/`; `vercel.json` rewrites only
  `/api/*` to the function. `.vercel/`, `.env*` are git-ignored.

## Smoke checks (local, disposable Postgres)

```bash
python3 -m venv /tmp/vera-pgtest/venv && /tmp/vera-pgtest/venv/bin/pip install 'psycopg[binary]'
# start any disposable Postgres reachable via DATABASE_URL, e.g. a throwaway
# initdb cluster on 127.0.0.1, with an empty database.
DATABASE_URL=postgresql://…/vera_test_db VERA_DEPLOY_MODE=cloud \
  /tmp/vera-pgtest/venv/bin/python tests/test_cloud_smoke.py
python3 tests/test_local_regression.py   # local SQLite mode must stay green
```

The legacy smoke suite requires prior schema initialization. For the current PostgreSQL regression run `VERA_TEST_PG=disposable pg_virtualenv python -m unittest -q` on a machine with PostgreSQL tools. The legacy smoke covers: CLI-style
provisioning, second-provision refusal, HTTP setup block, login
(case-insensitive username), wrong-password rejection, `Secure` cookies,
project create/read, all six blocked-endpoint families (501), cross-origin
write rejection, and persistence across a fresh service instance (simulated
cold start). Tests live in `tests/` which is git-ignored by repo policy.

## Troubleshooting

- `500` right after deploy with `DATABASE_URL` set → check the Vercel
  function logs for the *error class* only; verify the pooled (not direct)
  Neon string and that `VERA_DEPLOY_MODE=cloud` is present in the same
  environment (Production vs Preview are separate).
- Login works but data “reset” between deploys → one of the environments is
  pointing at a different database/branch. Compare branch names, not hosts.
- `501 unsupported_in_cloud` → expected for upload/OCR endpoints (above).
