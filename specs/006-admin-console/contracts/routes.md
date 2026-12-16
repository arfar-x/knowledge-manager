# Contract: The Admin Console's HTTP Surface

The operator's door. Starlette app, single event-loop thread; handlers are
`async` on purpose, and anything slow that touches no database goes to a
worker thread.

## Universal rules

- **Authentication (FR-ADM-01, FR-AUTH-09):** without a valid session — the
  shared token's cookie, or the SSO session when SSO is live — every
  endpoint but `GET /health` answers 401. The admin token is at least 32
  characters and compared in constant time.
- **CSRF (FR-ADM-03):** a request that changes anything (non-safe method)
  MUST carry the console's own header (`x-kb-admin: 1`) and, when the
  browser sends an `Origin`, one that matches the console; otherwise 403.
- **Session cookie (FR-ADM-02):** signed, `HttpOnly`, `SameSite=Strict`,
  keyed by the shared token — or by `ADMIN_SESSION_SECRET` when SSO is live,
  which is what retires the shared token. Repeated failed logins are slowed
  down (a bounded failure window per client).
- **No secrets out (FR-ADM-15):** no response contains the value of an
  environment variable, a token or a password; a credential is reported
  only as set or not set. What the console knows about credentials comes
  from the scheduler's heartbeat (FR-SCH-12): names and yes/no.
- **Body bound (FR-ADM-18):** 1 MiB for every endpoint except saving a
  record; for that, the size the catalog keeps plus room for the JSON
  around it. A larger body is refused (413) without being read in full.
- **Health (FR-ADM-17):** `GET /health` fails when the database cannot be
  reached — a console holding a dead connection is not reported healthy.

## Routes

| Route | Method | Purpose |
|---|---|---|
| `/health` | GET | Liveness, including a database ping (FR-ADM-17). Unauthenticated by design. |
| `/auth/login` | GET | Start the provider login (mounted only when SSO is configured). |
| `/auth/callback` | GET | Complete it: verify the id_token (signature, issuer, audience, nonce, expiry), admit only the `admin` role (FR-AUTH-09). |
| `/api/session` | GET / POST / DELETE | Session state (reports whether SSO is live); log in with the shared token; log out. |
| `/api/config` | GET | What the console knows about the source configuration — kinds and settings, no values of secrets (FR-ADM-15). |
| `/api/overview` | GET | What `status` reports (FR-CLI-04), plus scheduler aliveness (FR-SCH-12), approval and its origin (FR-CFG-05), what is queued, the last day's runs (FR-ADM-05). |
| `/api/sources` | GET | The configured sources with their state (FR-ADM-11). |
| `/api/sources/preview` | POST | Step one of the two-step edit: validate the edited file with the scheduler's own models, return the diff and warnings (FR-CFG-10, FR-ADM-11). |
| `/api/sources/apply` | POST | Step two: carries the preview's fingerprint and explicit confirmation; a changed fingerprint refuses (FR-CFG-10). |
| `/api/sources/revisions` | GET | The configuration's revision history, including hand edits (FR-CFG-12). |
| `/api/sources/{id}/purge-content` | POST | Request a purge of a source's kept text (FR-ADM-09); refuses `form` — manual records are always kept readable. |
| `/api/sources/{id}/retire` | POST | Request retirement of a source's entries (FR-ADM-16); refuses `form` and a still-enabled source. |
| `/api/forms` | GET / POST | List the manual records; create one (FR-ADM-12). Saving queues the publish sync. |
| `/api/forms/draft-summary` | POST | Ask for a record's summary on demand; the result is a draft, stored only when the operator saves it (FR-ADM-13). |
| `/api/forms/{slug}` | GET / PUT / DELETE | Read, update, delete one record. Update refuses a record saved by someone else since the editor opened it (FR-ADM-19). |
| `/api/forms/{slug}/content` | GET | The record's kept text in pages, the way an agent reads it (FR-CNT-08, FR-ADM-14). |
| `/api/schedules` | GET | Every source and mechanism: cadence, last run, next due — disabled shown as disabled, not omitted (FR-ADM-07, FR-SCH-13). |
| `/api/runs` | GET | Runs, listable by source, status and mode, newest first and paged (FR-ADM-06). |
| `/api/runs/{id}` | GET | One run in full (FR-SCH-09, FR-ADM-06). |
| `/api/issues` | GET | What needs attention: failed and warning runs with their rejected documents, failed refreshes (FR-ADM-10). |
| `/api/gaps` | GET | The gap log — what people searched for and did not find (FR-SRCH-07, FR-ADM-10). |
| `/api/check` | POST | Run the dependency check (capability 003's `check`). |
| `/api/sync` | POST | Request a sync: one source or every enabled source, incremental or full, dry run, forced (FR-ADM-08, FR-REC-12). Returns at once; progress comes from the run it produces. |
| `/api/sync/requests` | GET | The queued requests (FR-ADM-08). |
| `/api/sync/requests/{id}` | DELETE | Cancel a request that has not started (FR-SCH-11). |
| `/{path}` | GET | The single-page app. |

## The console never writes the catalog (FR-ADM-04)

Its database role (`kb_admin`) cannot: it reads everything and writes only
the console's own tables — manual records, the configuration's revision
history, and sync requests. Anything that changes entries — a sync, a purge,
retiring a source, publishing a manual record — is a `sync_request` row the
scheduler carries out (capability 004, FR-SCH-11). A test proves the grant.