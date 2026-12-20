"""The admin console's HTTP API and single-page app.

`build_app` takes everything it touches as arguments, like `webhook.build_app`,
so each rule here is provable with a test client and in-memory fakes.

Handlers are `async` on purpose, though they call blocking database code: one
event-loop thread means one connection used by one caller at a time, which is
all an admin console needs and rules out two requests interleaving their
transactions on a shared connection. Anything slow that touches no database
(the summarizer, a model call) goes to a worker thread.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from authlib.integrations.starlette_client import OAuthError
from pydantic import TypeAdapter, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from kb.adapters.inbound.admin import views
from kb.adapters.inbound.admin.auth import COOKIE, Auth, csrf_ok, same_origin
from kb.adapters.outbound.oidc import caller_from_claims
from kb.adapters.outbound.source_factory import missing_credentials
from kb.application.ports.clock import Clock
from kb.application.ports.heartbeat import HeartbeatStore
from kb.application.ports.source_files import FileNotWritable, SourceChange
from kb.application.ports.run_log import RunLog
from kb.application.ports.sync_queue import ALL_SOURCES, RequestStatus, SyncQueue
from kb.application.use_cases.console_status import assess
from kb.application.use_cases.draft_summary import NothingToSummarize
from kb.application.use_cases.edit_sources import Conflict, InvalidChange, NotConfirmed
from kb.application.use_cases.manage_forms import (
    FormExists,
    FormInvalid,
    FormNotFound,
    RecordChanged,
    publication_state,
)
from kb.application.use_cases.request_sync import InvalidRequest, RequestSync
from kb.application.use_cases.schedule import ScheduleState, next_due
from kb.config import AdminSettings
from kb.domain.content import DEFAULT_RAW_CONTENT_MAX_BYTES
from kb.domain.entry import EntryType, fetch_hint_for
from kb.domain.identity import entry_id_for
from kb.domain.runs import RunStatus
from kb.domain.visibility import Caller
from kb.sources_config import FORM_SOURCE_ID, ConfigError, SourcesConfig, load

logger = logging.getLogger("kb.admin")

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass
class AdminServices:
    """Everything the console reads or asks for.

    `store` needs `status`, `top_misses`, `content_by_source` and
    `refresh_queue_summary` (the Postgres store has them; tests supply them).
    """

    store: Any
    runs: RunLog
    queue: SyncQueue
    heartbeats: HeartbeatStore
    clock: Clock
    sources_file: Path
    languages: tuple[str, ...] = ("en",)
    #: Has `check()`; None when no summarizer is configured.
    summarizer: Any = None
    #: `EditSources`; None when the console is not wired to edit the file.
    sources_editor: Any = None
    #: Manual records (FR-ADM-12..14): the records, `ManageForms`, `DraftSummary`
    #: (None without a summarizer) and a `GetEntry` that queues no refresh.
    forms: Any = None
    manage_forms: Any = None
    draft_summary: Any = None
    get_entry: Any = None
    #: `ConsoleSSO` (FR-AUTH-09); None when the console opens with the token.
    sso: Any = None
    #: The derived graph layer, read-only (specs/009-knowledge-graph): the
    #: console's role cannot write it, and the routes here are all GET.
    graph: Any = None
    #: `RelatedContext`, called with the operator's scope (FR-GRV-03).
    related: Any = None
    #: `SearchCatalog` (FR-ADM-23): the console's copy of `kb_search`, so an
    #: operator can see exactly what a tool call returns. None unwired.
    search: Any = None
    #: `EntityHub`, `ImpactWalk` and `TraceWalk` -- the search page's copies of
    #: the other phrase-applicable tools (FR-ADM-24), each called with the
    #: operator's scope (FR-GRV-03). None unwired.
    entity_hub: Any = None
    impact: Any = None
    trace: Any = None
    #: The code layer, read-only for the queue view (specs/010-cross-repo-
    #: facts): the console's role cannot write facts or decisions, and the
    #: review routes only read the queue and enqueue decisions (FR-COR-02).
    code_graph: Any = None
    extras: dict[str, Any] = field(default_factory=dict)


def _error(status: int, kind: str, message: str, **extra: Any) -> JSONResponse:
    return _json({"error": {"type": kind, "message": message, **extra}}, status)


class _Json(JSONResponse):
    def render(self, content: Any) -> bytes:
        return views.to_json(content).encode("utf-8")


def _json(content: Any, status: int = 200, **kwargs: Any) -> JSONResponse:
    return _Json(content, status_code=status, **kwargs)


def _sso_page(status: int, title: str, message: str) -> Response:
    """A plain HTML page for the SSO routes: the operator is mid-redirect, not
    in the app, so a JSON error would be a wall of text in a browser tab. The
    console's CSP allows inline styles and no script runs here (FR-AUTH-09)."""
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{title} &middot; Knowledge Manager console</title>"
        "<style>body{font-family:system-ui,sans-serif;background:#020617;color:#e2e8f0;"
        "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}"
        "main{max-width:28rem;padding:2rem}h1{font-size:1.25rem;margin:0 0 .75rem}"
        "p{color:#94a3b8;line-height:1.5}a{color:#818cf8}</style></head><body><main>"
        f"<h1>{title}</h1><p>{message}</p>"
        '<p><a href="/">Back to the console</a></p>'
        "</main></body></html>",
        status_code=status,
    )


#: What any request body may be, except a record's. Nothing but a record is big:
#: a source change or a sync request is a few hundred bytes.
MAX_BODY_BYTES = 1024 * 1024
#: A record's text may be as large as the catalog keeps (spec §6.10), plus the
#: JSON around it and room for escaping.
MAX_RECORD_BODY_BYTES = DEFAULT_RAW_CONTENT_MAX_BYTES + 2 * 1024 * 1024
#: A correction's instructions are a sentence or two, not an essay: the cap
#: keeps one request's payload small and the re-extraction prompt bounded.
MAX_INSTRUCTIONS = 2000


class RequestTooLarge(InvalidRequest):
    pass


async def _body(request: Request, *, limit: int = MAX_BODY_BYTES) -> dict[str, Any]:
    # Refused by its declared size before a byte is read, and again while
    # reading, because a client may declare nothing (FR-ADM-18).
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise RequestTooLarge(f"the request is larger than the {limit // 1024} KiB this endpoint accepts")
    received = bytearray()
    async for chunk in request.stream():
        received += chunk
        if len(received) > limit:
            raise RequestTooLarge(f"the request is larger than the {limit // 1024} KiB this endpoint accepts")
    try:
        payload = json.loads(bytes(received))
    except ValueError as exc:
        raise InvalidRequest("the request body is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise InvalidRequest("the request body must be a JSON object")
    return payload


def _flag(payload: Mapping[str, Any], name: str) -> bool:
    value = payload.get(name, False)
    if not isinstance(value, bool):
        raise InvalidRequest(f"{name!r} must be true or false")
    return value


def build_app(
    *,
    settings: AdminSettings,
    services: AdminServices,
    now: Callable[[], float] | None = None,
) -> Starlette:
    import time

    sso_live = settings.sso_live
    if sso_live and settings.token:
        logger.warning("ADMIN_TOKEN is set but console SSO is live; the token is retired (FR-AUTH-09)")
    # One credential path at a time (FR-AUTH-09): the shared token, or the
    # provider's session secret. With SSO live the token is retired outright
    # -- it is neither a valid bearer nor the cookie's key any more.
    auth = Auth(
        settings.session_secret if sso_live else settings.token,
        session_seconds=settings.session_hours * 3600,
        now=now or time.time,
        bearer_token=None if sso_live else settings.token,
    )
    request_sync = RequestSync(services.queue, services.clock)
    static_dir = Path(settings.static_dir)

    # -- plumbing ------------------------------------------------------------
    def protected(handler: Callable[[Request], Awaitable[Response]]):
        async def wrapped(request: Request) -> Response:
            how = auth.authenticated(request)
            if how is None:
                return _error(401, "unauthorized", "log in with the admin token")
            # A bearer token is not ambient: a hostile page cannot make the
            # browser attach it. Only the cookie needs the CSRF check.
            if request.method not in SAFE_METHODS and how == "cookie" and not csrf_ok(request):
                return _error(403, "csrf", "this request did not come from the console")
            try:
                return await handler(request)
            except RequestTooLarge as exc:
                return _error(413, "too_large", str(exc))
            except InvalidRequest as exc:
                return _error(400, "invalid_request", str(exc))
            except InvalidChange as exc:
                return _error(400, "invalid_change", str(exc))
            except NotConfirmed as exc:
                return _error(400, "not_confirmed", str(exc))
            except Conflict as exc:
                return _error(409, "conflict", str(exc))
            except FormInvalid as exc:
                return _error(400, "invalid_record", str(exc))
            except NothingToSummarize as exc:
                return _error(400, "nothing_to_summarize", str(exc))
            except RecordChanged as exc:
                return _error(409, "changed", str(exc))
            except FormExists as exc:
                return _error(409, "exists", str(exc))
            except FormNotFound:
                return _error(404, "not_found", "no such record")
            except FileNotWritable as exc:
                return _error(409, "not_writable", str(exc))
            except Exception:
                logger.exception("%s %s failed", request.method, request.url.path)
                return _error(500, "internal", "the console hit an unexpected error; see its log")

        return wrapped

    def config() -> tuple[SourcesConfig | None, str | None]:
        try:
            # Lenient: this process has no source credentials, so the variables
            # that carry them cannot be resolved here. The scheduler, which can,
            # is the authority on whether the file is complete.
            # `env={}`: this process's environment is the console's own -- its
            # database URL, its token, the summarizer's key -- and must never be
            # what a `${VAR}` in the file resolves to (FR-ADM-15).
            return load(services.sources_file, lenient=True, env={}), None
        except ConfigError as exc:
            return None, str(exc)

    def approval(loaded: SourcesConfig | None) -> dict[str, Any]:
        """Whether syncing is on, and why -- as the scheduler sees it where only
        it can: SOURCES_APPROVED is in its environment, not this one's."""
        beat = services.heartbeats.last_beat()
        if beat is not None and beat.approved_from == "environment":
            return {"value": beat.approved, "from": beat.approved_from}
        if loaded is not None:
            return {"value": loaded.approved, "from": loaded.approved_from}
        return {"value": beat.approved if beat else True, "from": beat.approved_from if beat else "default"}

    def known_sources() -> set[str]:
        loaded, _ = config()
        # The built-in source is always there to be synced, configured or not.
        return ({s.id for s in loaded.sources} if loaded else set()) | {FORM_SOURCE_ID}

    # -- session -------------------------------------------------------------
    async def health(_: Request) -> Response:
        # Cheap, unauthenticated, and honest: a console whose database is gone
        # is not healthy, whatever its process is doing (FR-ADM-17).
        ping = getattr(services.store, "ping", None)
        if ping is not None:
            try:
                ping()
            except Exception:
                logger.warning("health check: the database is unreachable")
                return _json({"status": "database unavailable"}, 503)
        return _json({"status": "ok"})

    async def session_state(request: Request) -> Response:
        return _json({"authenticated": auth.authenticated(request) is not None, "sso_live": sso_live})

    async def login(request: Request) -> Response:
        if not csrf_ok(request):
            return _error(403, "csrf", "this request did not come from the console")
        if sso_live:
            # FR-AUTH-09: the token is retired, so say so instead of pretending
            # a correct token is a wrong one.
            return _error(401, "sso_live", "the console signs in through the provider; the shared token is retired")
        client = request.client.host if request.client else "unknown"
        wait = auth.locked_out(client)
        if wait:
            return _json(
                {"error": {"type": "too_many_attempts",
                           "message": f"too many failed logins; try again in {wait} s"}},
                429,
                headers={"Retry-After": str(wait)},
            )
        try:
            candidate = (await _body(request)).get("token", "")
        except InvalidRequest as exc:
            return _error(400, "invalid_request", str(exc))
        if not isinstance(candidate, str) or not auth.token_matches(candidate):
            auth.record_failure(client)
            return _error(401, "unauthorized", "that is not the admin token")
        auth.clear_failures(client)
        response = _json({"authenticated": True})
        response.set_cookie(
            COOKIE,
            auth.issue_cookie(),
            max_age=auth.ttl_seconds,
            httponly=True,
            samesite="strict",
            secure=settings.cookie_secure,
            path="/",
        )
        return response

    async def logout(request: Request) -> Response:
        if not same_origin(request):
            return _error(403, "csrf", "this request did not come from the console")
        response = _json({"authenticated": False})
        response.delete_cookie(COOKIE, path="/")
        return response

    # -- SSO (FR-AUTH-09): mounted only when the console is configured for it ---
    # Both routes are GET navigations: the CSRF header rule (FR-ADM-03) guards
    # requests that change state, and the flow's own CSRF protection is the
    # state parameter, checked by authlib against the session cookie.

    async def sso_start(request: Request) -> Response:
        try:
            return await services.sso.start(request)
        except OAuthError as exc:
            logger.warning("console SSO could not start: %s", exc)
            return _sso_page(
                502, "Sign-in could not start",
                "The provider could not be reached, or the console's client is misconfigured. "
                "An operator should check the console log.",
            )
        except Exception:
            logger.exception("console SSO start failed")
            return _sso_page(500, "Sign-in could not start", "The console hit an unexpected error; see its log.")

    async def sso_callback(request: Request) -> Response:
        try:
            token = await services.sso.finish(request)
        except OAuthError as exc:
            logger.warning("console SSO callback refused: %s", exc)
            return _sso_page(
                400, "Sign-in failed",
                "The sign-in could not be completed -- it may have expired or already been used. "
                "Start again from the console.",
            )
        except Exception:
            logger.exception("console SSO callback failed")
            return _sso_page(500, "Sign-in failed", "The console hit an unexpected error; see its log.")
        try:
            caller = caller_from_claims(token.get("userinfo") or {})
        except ValueError as exc:
            logger.warning("console SSO: the provider's claims could not be read: %s", exc)
            return _sso_page(400, "Sign-in failed", "The provider's response could not be read. An operator should check the console log.")
        if not caller.operator:
            # Signed in, but not an operator: the console is for the `admin` role only.
            return _sso_page(403, "Not an admin", "You are signed in, but this account does not hold the admin role this console requires.")
        response = RedirectResponse("/", status_code=302)
        response.set_cookie(
            COOKIE,
            auth.issue_cookie(),
            max_age=auth.ttl_seconds,
            httponly=True,
            samesite="strict",
            secure=settings.cookie_secure,
            path="/",
        )
        return response

    # -- reads ---------------------------------------------------------------
    async def get_config(_: Request) -> Response:
        loaded, error = config()
        return _json(
            {
                "languages": list(services.languages),
                "summarizer_configured": services.summarizer is not None,
                "entry_types": [t.value for t in EntryType],
                "sources_file": services.sources_file.name,
                "config_error": error,
                "kinds": ["confluence", "jira", "gitlab"],
                "manual_records": services.manage_forms is not None,
            }
        )

    async def overview(_: Request) -> Response:
        now_ = services.clock.now()
        loaded, error = config()
        beat = services.heartbeats.last_beat()
        stats = services.runs.run_stats(since=now_ - timedelta(hours=24))
        queued = services.queue.list_requests(statuses=[RequestStatus.QUEUED], limit=200)
        running = services.queue.list_requests(statuses=[RequestStatus.RUNNING], limit=200)
        # The file is fresher than the scheduler's last tick: an operator who has
        # just switched syncing off should see it now, not at the next beat. But
        # the scheduler sees what this process cannot -- SOURCES_APPROVED in
        # its environment overrides the file, and an unset ${VAR} stops its
        # (strict) reading of the file -- so what it reported wins on those.
        effective = beat
        if beat is not None and loaded is not None and beat.approved_from != "environment":
            effective = beat.model_copy(
                update={"approved": loaded.approved, "approved_from": loaded.approved_from,
                        **({} if beat.config_error else {"config_error": None})}
            )
        elif beat is not None and error is not None and not beat.config_error:
            effective = beat.model_copy(update={"config_error": error})
        assessment = assess(
            heartbeat=effective,
            now=now_,
            stats=stats,
            latest_runs=services.runs.latest_per_source(),
            running_requests=len(running),
            sources_enabled=len(loaded.enabled_sources()) if loaded else 0,
        )
        status = services.store.status()
        last = services.runs.list_runs(limit=1)
        return _json(
            {
                "now": now_,
                "health": assessment.health,
                "problems": list(assessment.problems),
                "scheduler": views.heartbeat_view(beat, assessment.scheduler_alive),
                "approved": approval(loaded),
                "config_error": (effective.config_error if effective is not None else None) or error,
                "entries": status["entries"],
                "by_type": status["by_type"],
                "overrides": status["overrides"],
                "gaps": status["gaps"],
                "raw_content": status["raw_content"],
                "runs_24h": {**stats.model_dump(), "success_rate": stats.success_rate},
                "queue": {"queued": len(queued), "running": len(running)},
                "refresh_queue": services.store.refresh_queue_summary(),
                "sources": {
                    "configured": len(loaded.sources) if loaded else 0,
                    "enabled": len(loaded.enabled_sources()) if loaded else 0,
                },
                "last_run": views.run_summary(last[0] if last else None),
            }
        )

    def manual_card(entries: int | None = None) -> dict[str, Any] | None:
        """The built-in source, shown beside the configured ones."""
        if services.forms is None:
            return None
        records = services.forms.list()
        pending = sum(1 for r in records if publication_state(r, services.store) == "pending")
        if entries is None:
            entries = next(
                (row["entries"] for row in services.store.status()["by_source"]
                 if row["source_id"] == FORM_SOURCE_ID), 0,
            )
        latest = services.runs.latest_per_source().get(FORM_SOURCE_ID)
        return {
            "id": FORM_SOURCE_ID,
            "records": len(records),
            "pending": pending,
            "entries": entries,
            "last_run": views.run_summary(latest),
        }

    async def sources(_: Request) -> Response:
        editor = services.sources_editor
        if editor is not None:
            # Notice a hand edit of the file, and catch the copy up to it.
            editor.sync_mirror()
        origins = editor.origins() if editor is not None else {}
        loaded, error = config()
        if loaded is None:
            return _json(
                {"sources": [], "config_error": error, "editable": False, "orphans": [],
                 "manual": manual_card()}
            )
        status = services.store.status()
        entries = {row["source_id"]: row["entries"] for row in status["by_source"]}
        configured = {s.id for s in loaded.sources}
        orphans = [
            {"source_id": row["source_id"], "entries": row["entries"]}
            for row in status["by_source"]
            if row["source_id"] not in configured and row["source_id"] != FORM_SOURCE_ID
        ]
        content = services.store.content_by_source()
        latest = services.runs.latest_per_source()
        beat = services.heartbeats.last_beat()
        credentials = beat.credentials if beat else {}
        return _json(
            {
                "config_error": None,
                "editable": editor is not None and editor.writable(),
                "defaults": {
                    "mechanisms": views._without_empty(loaded.defaults.mechanisms.model_dump(exclude_none=True)),
                    "raw_content_max_bytes": loaded.defaults.raw_content_max_bytes,
                },
                "approved": approval(loaded),
                "orphans": orphans,
                "manual": manual_card(entries.get(FORM_SOURCE_ID, 0)),
                "sources": [
                    views.source_card(
                        source,
                        loaded,
                        entries=entries.get(source.id, 0),
                        content=content.get(source.id),
                        last_run=latest.get(source.id),
                        credentials=credentials.get(source.id),
                        origin=origins.get(source.id, "yaml"),
                    )
                    for source in loaded.sources
                ],
            }
        )

    async def schedules(_: Request) -> Response:
        loaded, error = config()
        if loaded is None:
            return _json({"rows": [], "config_error": error})
        now_ = services.clock.now()
        recent = services.runs.list_runs(limit=200)
        running_keys = frozenset(
            f"{r.mechanism}:{r.source_id}" for r in recent if r.status is RunStatus.RUNNING
        )
        state = ScheduleState(
            last_run=services.runs.last_scheduled(), since=now_, running=running_keys
        )
        newest: dict[tuple[str, str | None], Any] = {}
        for run in recent:  # newest first, so the first seen is the latest
            newest.setdefault((run.mechanism, None if run.source_id == "*" else run.source_id), run)
        rows = []
        for row in next_due(loaded, state, now_):
            result = newest.get((row.kind.value, row.source_id))
            rows.append({**row.model_dump(mode="json"), "last_result": views.run_summary(result)})
        return _json(
            {
                "now": now_,
                "approved": approval(loaded),
                "rows": rows,
                "config_error": None,
            }
        )

    def _progress_of(run) -> dict[str, int | None]:
        """{done, total} (FR-ADM-23). `done` counts the run's own `#` log
        lines -- the only progress a run records about itself; `total` is
        the run's own expected total when its source stated one, else the
        last completed full run's seen count: an estimate for a run in
        progress, and the only total a lazy source ever gives."""
        return {
            "done": sum(1 for line in services.runs.run_lines(run.id) if line.startswith("#")),
            "total": (
                run.docs_total
                if run.docs_total is not None
                else services.runs.last_full_seen(run.source_id, excluding_run=run.id)
            ),
        }

    def _live_progress(run) -> dict[str, int | None] | None:
        """`_progress_of` for a run in progress, else None: a finished run
        needs no bar, and its counts are already in its row (FR-ADM-26)."""
        return _progress_of(run) if run.status is RunStatus.RUNNING else None

    async def runs_list(request: Request) -> Response:
        q = request.query_params
        try:
            status = RunStatus(q["status"]) if q.get("status") else None
            before = int(q["before"]) if q.get("before") else None
            limit = int(q.get("limit", 50))
        except ValueError as exc:
            raise InvalidRequest("status, before and limit must be a known status and numbers") from exc
        found = services.runs.list_runs(
            source_id=q.get("source") or None,
            statuses=[status] if status is not None else None,
            mode=q.get("mode") or None,
            before_id=before, limit=limit,
        )
        limit = max(1, min(limit, 200))
        return _json(
            {
                "runs": [{**views.run_summary(r), "progress": _live_progress(r)} for r in found],
                "next_before": found[-1].id if len(found) == limit else None,
            }
        )

    async def run_get(request: Request) -> Response:
        try:
            run_id = int(request.path_params["run_id"])
        except ValueError:
            return _error(404, "not_found", "no such run")
        run = services.runs.get_run(run_id)
        if run is None:
            return _error(404, "not_found", "no such run")
        return _json(views.run_detail(run))

    async def run_lines(request: Request) -> Response:
        # The run's own log lines plus how far it has got (FR-ADM-23).
        try:
            run_id = int(request.path_params["run_id"])
        except ValueError:
            return _error(404, "not_found", "no such run")
        run = services.runs.get_run(run_id)
        if run is None:
            return _error(404, "not_found", "no such run")
        lines = services.runs.run_lines(run_id)
        return _json(
            {
                "lines": lines,
                "progress": _progress_of(run),
            }
        )

    async def issues(_: Request) -> Response:
        loaded, error = config()
        beat = services.heartbeats.last_beat()
        # The status filter belongs in the query: scanning the newest runs of
        # any status would hide a failure behind a hundred since-successful
        # runs, while the overview keeps counting it.
        problem_runs = services.runs.list_runs(
            statuses=[RunStatus.ERROR, RunStatus.WARNING], limit=30
        )
        missing: list[dict[str, Any]] = []
        if loaded and beat:
            for source in loaded.enabled_sources():
                variables = beat.credentials.get(source.id, {})
                if variables and missing_credentials(source, variables):
                    missing.append({"source_id": source.id, "kind": source.kind, "variables": variables})
        return _json(
            {
                "config_error": error,
                "summarizer": (
                    {"state": beat.summarizer, "error": beat.summarizer_error} if beat else None
                ),
                "runs": [{**views.run_detail(r)} for r in problem_runs],
                "missing_credentials": missing,
                "refresh_queue": services.store.refresh_queue_summary(),
                "gaps": services.store.top_misses(limit=20),
            }
        )

    async def gaps(request: Request) -> Response:
        try:
            limit = max(1, min(int(request.query_params.get("limit", 50)), 200))
        except ValueError as exc:
            raise InvalidRequest("limit must be a number") from exc
        return _json({"gaps": services.store.top_misses(limit=limit)})

    # -- the console's copy of the search tool (FR-ADM-23) ----------------------
    # Same use case, same payload, the operator's scope like every other
    # catalog read here: an operator inspects what an agent's `kb_search`
    # would return, without holding a token for the model-facing door.

    def _string_list(payload: Mapping[str, Any], name: str) -> list[str]:
        value = payload.get(name)
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise InvalidRequest(f"{name} must be a list of strings")
        return value

    async def search(request: Request) -> Response:
        if services.search is None:
            return _error(503, "search_unavailable", "the search use case is not wired")
        payload = await _body(request)
        catalog = [q for q in _string_list(payload, "catalog_queries") if q.strip()]
        if not catalog:
            # The tool refuses a search that cannot reach the catalog; the
            # console refuses it the same way, with the same reason.
            raise InvalidRequest(
                "catalog_queries is required: pass the same question rewritten in the "
                f"catalog's language ({' and '.join(services.languages)}), then search again."
            )
        try:
            parsed_types = [EntryType(t) for t in _string_list(payload, "types")]
        except ValueError as exc:
            raise InvalidRequest(str(exc)) from exc
        limit = payload.get("limit")
        if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool)):
            raise InvalidRequest("limit must be a number")
        queries = _string_list(payload, "queries")
        result = services.search.execute(
            [*queries, *catalog],
            types=parsed_types,
            tags=_string_list(payload, "tags"),
            limit=limit,
            caller=Caller.operator_tool(),
        )
        response: dict[str, Any] = {
            "hits": [hit.tool_payload() for hit in result.hits],
            "queries": list(result.queries),
            "notes": list(result.notes),
        }
        if result.relations:
            # The console shows what the tool returns, signal included
            # (FR-ADM-24, FR-SRCH-14).
            response["relations"] = [relation.model_dump() for relation in result.relations]
        return _json(response)

    # -- the search page's other tool copies (FR-ADM-24) ------------------------
    # `kb_entity`, `kb_impact` and `kb_trace`, asked with the page's one phrase.
    # The tool's own payload comes back as returned -- a structured not-found
    # IS the tool's answer for a phrase nothing knows, so it travels as the
    # payload, not as an HTTP error; only a malformed request is refused.

    def _phrase(payload: Mapping[str, Any], name: str) -> str:
        value = payload.get(name)
        if not isinstance(value, str) or not value.strip():
            raise InvalidRequest(f"{name} must be a non-empty string")
        return value.strip()

    def _bounded_int(payload: Mapping[str, Any], name: str) -> int | None:
        value = payload.get(name)
        if value is None:
            return None
        if not isinstance(value, int) or isinstance(value, bool):
            raise InvalidRequest(f"{name} must be a number")
        return value

    async def entity(request: Request) -> Response:
        if services.entity_hub is None:
            return _error(503, "entity_unavailable", "the entity hub is not wired")
        name = _phrase(await _body(request), "name")
        hub = services.entity_hub.execute(name, caller=Caller.operator_tool())
        if hub is None:
            # The tool's own not-found answer, verbatim: the page shows what
            # the tool returns, and for a name the catalog does not know that
            # is this dict.
            return _json(
                {
                    "error": {
                        "type": "not_found",
                        "message": (
                            f"the catalog does not know {name!r}; try kb_search with the "
                            "question as the user phrased it"
                        ),
                    }
                }
            )
        return _json(
            {
                "name": hub.name,
                "normalized": hub.normalized,
                "aliases": list(hub.aliases),
                "entry_count": hub.entry_count,
                "source_count": hub.source_count,
                # The page shows what the tool returns, sample flags included
                # (FR-ADM-24, FR-GRP-07). The console asks no filters, so the
                # sample is the tool's default.
                "truncated": hub.truncated,
                "facets": [
                    {
                        "source_id": facet.source_id,
                        "owner_team": facet.owner_team,
                        "entry_count": facet.entry_count,
                        "entries": [
                            {"id": e.id, "title": dict(e.title), "fetch": e.fetch}
                            for e in facet.entries
                        ],
                    }
                    for facet in hub.facets
                ],
            }
        )

    async def impact(request: Request) -> Response:
        if services.impact is None:
            return _error(503, "impact_unavailable", "the impact walk is not wired")
        payload = await _body(request)
        target = _phrase(payload, "target")
        answers = services.impact.execute(
            target,
            caller=Caller.operator_tool(),
            depth=_bounded_int(payload, "depth"),
            limit=_bounded_int(payload, "limit"),
        )
        return _json(answers.tool_payload())

    async def trace(request: Request) -> Response:
        if services.trace is None:
            return _error(503, "trace_unavailable", "the trace walk is not wired")
        payload = await _body(request)
        start = _phrase(payload, "start")
        direction = payload.get("direction")
        if direction is not None and not isinstance(direction, str):
            raise InvalidRequest("direction must be a string")
        try:
            answers = services.trace.execute(
                start, caller=Caller.operator_tool(), direction=direction or "downstream"
            )
        except ValueError as exc:
            # As over the MCP door: a direction that is not a direction is the
            # tool's structured bad_argument, not a transport failure.
            return _json({"error": {"type": "bad_argument", "message": str(exc)}})
        return _json(answers.tool_payload())

    # -- the graph view (specs/009-knowledge-graph) ---------------------------
    # Read-only by design (FR-GRV-04): every route is a GET, the console's
    # database role cannot write the graph tables, and there is no route that
    # returns the whole graph -- overview first, details on demand (D-9).
    # Corrections are made in the source documents and arrive at next sync.

    def _graph_or_503() -> Response | None:
        if services.graph is None:
            return _error(503, "graph_unavailable", "the graph layer is not wired")
        return None

    async def graph_top(request: Request) -> Response:
        unavailable = _graph_or_503()
        if unavailable is not None:
            return unavailable
        try:
            limit = max(1, min(int(request.query_params.get("limit", 20)), 100))
        except ValueError as exc:
            raise InvalidRequest("limit must be a number") from exc
        # FR-GRV-05: an optional term narrows by title, exact match first.
        query = (request.query_params.get("q") or "").strip() or None
        nodes = services.graph.top_nodes(limit=limit, query=query)
        return _json(
            {
                "nodes": [
                    {"entry_id": n.entry_id, "title": dict(n.title), "degree": n.degree}
                    for n in nodes
                ]
            }
        )

    async def graph_node(request: Request) -> Response:
        unavailable = _graph_or_503()
        if unavailable is not None:
            return unavailable
        entry_id = request.path_params["entry_id"]
        # The console sees every source (FR-GRV-03): the RBAC filtering of
        # FR-CHK-06/FR-REL-06 governs the model-facing doors, not this one.
        entry = services.store.get(entry_id)
        if entry is None or entry.deleted_at is not None:
            return _error(404, "not_found", f"no entry with id {entry_id!r}")
        counts = services.graph.node_counts(entry_id)
        return _json(
            {
                "entry": entry.model_dump(mode="json"),
                "counts": {"chunks": counts.chunks, "edges": counts.edges} if counts else None,
                "fetch": fetch_hint_for(
                    entry.id, entry.location,
                    has_content=entry_id in services.store.content_ids([entry_id]),
                ),
            }
        )

    async def graph_relations(request: Request) -> Response:
        unavailable = _graph_or_503()
        if unavailable is not None:
            return unavailable
        entry_id = request.path_params["entry_id"]
        kinds = request.query_params.get("kinds")
        try:
            limit = int(request.query_params.get("limit", 20))
        except ValueError as exc:
            raise InvalidRequest("limit must be a number") from exc
        try:
            offset = int(request.query_params.get("offset", 0))
        except ValueError as exc:
            raise InvalidRequest("offset must be a number") from exc
        view = services.related.execute(
            entry_id,
            kinds=[k for k in (kinds or "").split(",") if k] or None,
            limit=limit,
            offset=offset,
            caller=Caller.operator_tool(),
        )
        if view is None:
            return _error(404, "not_found", f"no entry with id {entry_id!r}")
        return _json(
            {
                "entry": view.entry,
                "fetch": view.fetch,
                "neighbors": [n.model_dump(mode="json") for n in view.neighbors],
                "chunks": [dict(c) for c in view.chunks],
                "next_offset": view.next_offset,
            }
        )

    async def graph_chunks(request: Request) -> Response:
        unavailable = _graph_or_503()
        if unavailable is not None:
            return unavailable
        entry_id = request.path_params["entry_id"]
        try:
            limit = max(1, min(int(request.query_params.get("limit", 100)), 500))
        except ValueError as exc:
            raise InvalidRequest("limit must be a number") from exc
        chunks = services.graph.chunks_of(entry_id, limit=limit)
        return _json(
            {"chunks": [{"position": c.position, "text": c.text} for c in chunks]}
        )

    async def check(_: Request) -> Response:
        """`kb check`'s question, asked of the same things the console depends on."""
        report: dict[str, Any] = {"ready": True, "checks": {}}

        def record(name: str, ok: bool, **detail: Any) -> None:
            report["checks"][name] = {"ok": ok, **detail}
            if not ok:
                report["ready"] = False

        try:
            status = services.store.status()
            record("database", True, entries=status["entries"], migrations=status["migrations"])
        except Exception as exc:
            record("database", False, error=str(exc).strip()[:300])
        if services.summarizer is None:
            record("summarizer", False, error="OPENAI_BASE_URL and OPENAI_MODEL are not both set")
        else:
            result = await run_in_threadpool(services.summarizer.check)
            record("summarizer", bool(result.get("ok")),
                   **{k: v for k, v in result.items() if k != "ok"})
        loaded, error = config()
        record("sources", loaded is not None, error=error,
               enabled=[s.id for s in loaded.enabled_sources()] if loaded else [])
        beat = services.heartbeats.last_beat()
        record("scheduler", bool(beat), error=None if beat else "the scheduler has never reported")
        return _json(report)

    # -- asking the scheduler --------------------------------------------------
    async def sync_requests(request: Request) -> Response:
        wanted = request.query_params.get("status")
        try:
            statuses = [RequestStatus(s) for s in wanted.split(",")] if wanted else None
        except ValueError as exc:
            raise InvalidRequest("status must be queued, running, done, failed or cancelled") from exc
        found = services.queue.list_requests(statuses=statuses, limit=50)
        waiting = sorted(r.id for r in found if r.status is RequestStatus.QUEUED)
        # A request the scheduler is serving carries one run at a time (it
        # walks its targets one by one). Attribute the running runs to it by
        # when it claimed the request and which source the run belongs to
        # (FR-ADM-26); a run started before the claim is another's.
        running = (
            services.runs.list_runs(statuses=[RunStatus.RUNNING], limit=200)
            if any(r.status is RequestStatus.RUNNING for r in found)
            else []
        )

        def carried_progress(req):
            if req.status is not RequestStatus.RUNNING:
                return None
            candidates = [
                run
                for run in running
                if (req.source_id == ALL_SOURCES or run.source_id == req.source_id)
                and (req.started_at is None or run.started_at >= req.started_at)
            ]
            if not candidates:
                return None
            return _progress_of(max(candidates, key=lambda run: run.started_at))

        return _json(
            {
                "requests": [
                    {**r.model_dump(mode="json"),
                     "position": waiting.index(r.id) + 1 if r.id in waiting else None,
                     "progress": carried_progress(r)}
                    for r in found
                ]
            }
        )

    async def sync_create(request: Request) -> Response:
        payload = await _body(request)
        request_id = request_sync.sync(
            source_id=str(payload.get("source_id", "")),
            known_sources=known_sources(),
            mode=str(payload.get("mode", "incremental")),
            dry_run=_flag(payload, "dry_run"),
            forced=_flag(payload, "force"),
        )
        return _json({"request_id": request_id}, 202)

    async def sync_cancel(request: Request) -> Response:
        try:
            request_id = int(request.path_params["request_id"])
        except ValueError:
            return _error(404, "not_found", "no such request")
        if not request_sync.cancel(request_id):
            return _error(409, "already_finished", "that request has already finished or does not exist")
        return _json({"cancelled": request_id})

    # -- the review queue (specs/010-cross-repo-facts, FR-COR-02) ----------------
    # The console never writes generated data: these routes read the queue of
    # inferred facts, and a decision is written as one `sync_request` row --
    # the one table the admin role may write -- which the scheduler alone
    # carries out. There is no route here that writes a fact, a decision or a
    # code-graph row (the grant test proves it, SC-008).

    def _code_graph_or_503() -> Response | None:
        if services.code_graph is None:
            return _error(503, "review_unavailable", "the code layer is not wired")
        return None

    def review_row(row: Any) -> dict[str, Any]:
        fact = row.fact
        return {
            "fact_key": fact.key,
            "kind": fact.kind,
            "subject": fact.subject,
            "object": fact.object,
            "grade": fact.grade.value,
            "confidence": fact.confidence,
            "evidence": fact.evidence.model_dump(),
            "repos": list(fact.repos),
            "conditions": list(fact.conditions),
            "pending": row.pending,
            # The decision that still applies, when one does: pending is the
            # absence of one, never a state to clear (FR-COR-04).
            "decision": (
                {"action": row.decision.action.value, "decided_at": row.decision.decided_at}
                if row.decision is not None
                else None
            ),
        }

    async def review_list(request: Request) -> Response:
        unavailable = _code_graph_or_503()
        if unavailable is not None:
            return unavailable
        try:
            limit = max(1, min(int(request.query_params.get("limit", 50)), 200))
        except ValueError as exc:
            raise InvalidRequest("limit must be a number") from exc
        cursor = request.query_params.get("cursor") or ""
        try:
            offset = int(cursor) if cursor else 0
            if offset < 0:
                raise ValueError
        except ValueError as exc:
            raise InvalidRequest("cursor is not understood") from exc
        # The queue is paginated -- no full-table route exists (the
        # overview-first rule). Offset is opaque to the client; the store
        # serves the queue in order, so the page is a slice of the head. One
        # row past the page is fetched to know whether another one follows.
        rows = services.code_graph.review_facts(
            caller=Caller.operator_tool(), limit=offset + limit + 1
        )
        page = rows[offset : offset + limit]
        return _json(
            {
                "rows": [review_row(row) for row in page],
                "next_cursor": str(offset + limit) if len(rows) > offset + limit else None,
            }
        )

    async def review_decision(request: Request) -> Response:
        unavailable = _code_graph_or_503()
        if unavailable is not None:
            return unavailable
        payload = await _body(request)
        action = str(payload.get("action", ""))
        instructions = payload.get("instructions")
        if instructions is not None:
            instructions = str(instructions)
            if len(instructions) > MAX_INSTRUCTIONS:
                raise InvalidRequest(
                    f"instructions are capped at {MAX_INSTRUCTIONS} characters"
                )
        request_id = request_sync.review_fact(
            fact_key=str(request.path_params["fact_key"]),
            action=action,
            instructions=instructions,
        )
        return _json({"request_id": request_id}, 202)

    async def purge_content(request: Request) -> Response:
        if request.path_params["source_id"] == FORM_SOURCE_ID:
            raise InvalidRequest("manual records are always kept readable: that is how agents read them")
        request_id = request_sync.purge_content(
            source_id=request.path_params["source_id"], known_sources=known_sources()
        )
        return _json({"request_id": request_id}, 202)

    # -- changing the source configuration (FR-CFG-10) ---------------------------
    def editor():
        if services.sources_editor is None:
            raise InvalidRequest("this console is not set up to edit the source configuration")
        return services.sources_editor

    def parse_change(payload: dict[str, Any]) -> SourceChange:
        try:
            return TypeAdapter(SourceChange).validate_python(payload.get("change"))
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(str(p) for p in d['loc'])}: {d['msg']}" for d in exc.errors())
            raise InvalidRequest(f"the change is not understood: {problems}") from exc

    async def sources_preview(request: Request) -> Response:
        change = parse_change(await _body(request))
        return _json(editor().preview(change))

    async def sources_apply(request: Request) -> Response:
        payload = await _body(request)
        change = parse_change(payload)
        etag = payload.get("etag")
        if not isinstance(etag, str) or not etag:
            raise InvalidRequest("apply the preview you were shown: send its etag")
        client = request.client.host if request.client else "unknown"
        applied = editor().apply(
            change, etag=etag, actor=f"admin ({client})", confirmed=payload.get("confirm") is True
        )
        return _json(applied)

    async def sources_revisions(request: Request) -> Response:
        try:
            limit = max(1, min(int(request.query_params.get("limit", 50)), 200))
        except ValueError as exc:
            raise InvalidRequest("limit must be a number") from exc
        editor().sync_mirror()
        return _json({"revisions": editor().revisions(limit=limit)})

    async def retire_source(request: Request) -> Response:
        if request.path_params["source_id"] == FORM_SOURCE_ID:
            raise InvalidRequest("manual records are retired by deleting them, one by one")
        loaded, _ = config()
        if loaded is not None and any(
            s.id == request.path_params["source_id"] and s.enabled for s in loaded.sources
        ):
            raise InvalidRequest(
                "that source is still enabled: disable or delete it first, or the next sync brings its entries back"
            )
        live = {row["source_id"] for row in services.store.status()["by_source"]}
        request_id = request_sync.retire_source(
            source_id=request.path_params["source_id"], sources_with_entries=live
        )
        return _json({"request_id": request_id}, 202)

    # -- manual records (FR-ADM-12..14) --------------------------------------------
    def forms_service():
        if services.manage_forms is None:
            raise InvalidRequest("this console is not set up for manual records")
        return services.manage_forms

    def record_view(record: Any) -> dict[str, Any]:
        entry = services.store.get(entry_id_for(FORM_SOURCE_ID, record.slug))
        served = entry is not None and entry.deleted_at is None
        return {
            **record.model_dump(mode="json"),
            "publication": publication_state(record, services.store),
            # What agents are told right now, which an unpublished edit has not changed.
            "published_summary": dict(entry.summary) if served else None,
        }

    async def forms_list(_: Request) -> Response:
        forms_service()
        return _json(
            {
                "records": [record_view(r) for r in services.forms.list()],
                "languages": list(services.languages),
                "summarizer_configured": services.draft_summary is not None,
                "max_bytes": DEFAULT_RAW_CONTENT_MAX_BYTES,
            }
        )

    async def forms_create(request: Request) -> Response:
        saved = forms_service().create(await _body(request, limit=MAX_RECORD_BODY_BYTES))
        return _json({"record": record_view(saved)}, 201)

    async def forms_get(request: Request) -> Response:
        forms_service()
        record = services.forms.get(request.path_params["slug"])
        if record is None:
            return _error(404, "not_found", "no such record")
        return _json({"record": record_view(record)})

    async def forms_update(request: Request) -> Response:
        payload = await _body(request, limit=MAX_RECORD_BODY_BYTES)
        expected = payload.pop("expected_revision", None)
        if expected is not None and (not isinstance(expected, int) or isinstance(expected, bool)):
            raise InvalidRequest("expected_revision must be a number")
        saved = forms_service().update(request.path_params["slug"], payload, expected_revision=expected)
        return _json({"record": record_view(saved)})

    async def forms_delete(request: Request) -> Response:
        forms_service().delete(request.path_params["slug"])
        return _json({"deleted": request.path_params["slug"]})

    async def forms_draft_summary(request: Request) -> Response:
        forms_service()
        if services.draft_summary is None:
            return _error(
                409, "no_summarizer",
                "no summarizer is configured (OPENAI_BASE_URL and OPENAI_MODEL), "
                "so a summary has to be written by hand",
            )
        payload = await _body(request)
        title, body = payload.get("title", {}), payload.get("body", "")
        if not isinstance(title, dict) or not isinstance(body, str):
            raise InvalidRequest("title must be an object of languages and body a string")
        try:
            kind = EntryType(payload.get("type", "doc"))
        except ValueError as exc:
            raise InvalidRequest("type is not a known entry type") from exc
        try:
            # The model call is slow and touches no database: off the event loop.
            draft = await run_in_threadpool(
                lambda: services.draft_summary.execute(
                    title={str(k): str(v) for k, v in title.items()}, body=body, entry_type=kind
                )
            )
        except NothingToSummarize:
            raise
        except Exception:
            # What a model endpoint says back is not for the browser: it can echo
            # the prompt, the URL or a key. The log has it.
            logger.exception("draft summary failed")
            return _error(502, "summarizer_failed", "the summarizer did not answer; see the console's log")
        return _json(
            {
                "draft": draft.model_dump(mode="json"),
                # The port degrades to a bare title when the model fails (FR-REC-06),
                # so an empty summary means "nothing usable came back", not success.
                "usable": bool(draft.summary),
            }
        )

    async def forms_content(request: Request) -> Response:
        forms_service()
        slug = request.path_params["slug"]
        try:
            offset = int(request.query_params.get("offset", 0))
        except ValueError as exc:
            raise InvalidRequest("offset must be a number") from exc
        record = services.forms.get(slug)
        if record is None:
            return _error(404, "not_found", "no such record")
        view = services.get_entry.execute(entry_id_for(FORM_SOURCE_ID, slug), offset=offset, caller=Caller.operator_tool())
        return _json(
            {
                "slug": slug,
                "publication": publication_state(record, services.store),
                # What `kb_get` would hand an agent -- None until the record is published.
                "content": view.content.model_dump(mode="json") if view and view.content else None,
                "entry": (
                    {"id": view.entry.id, "summary": view.entry.summary, "title": view.entry.title,
                     "hidden": view.hidden}
                    if view else None
                ),
            }
        )

    # -- the single-page app -------------------------------------------------
    async def spa(request: Request) -> Response:
        path = request.path_params.get("path", "")
        if path.startswith("api/") or path == "api":
            return _error(404, "not_found", "no such endpoint")
        if not static_dir.is_dir():
            return Response(
                "The console's web app is not built into this image. "
                "The API is available under /api.", media_type="text/plain", status_code=200,
            )
        root = static_dir.resolve()
        try:
            candidate = (root / path).resolve()
        except ValueError:  # a NUL byte in the path: not a file, and not an error
            candidate = root
        if path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(root / "index.html")

    api = lambda handler: protected(handler)  # noqa: E731 - reads as a table below
    sso_routes = (
        [
            Route("/auth/login", sso_start, methods=["GET"]),
            Route("/auth/callback", sso_callback, methods=["GET"]),
        ]
        if services.sso is not None
        else []
    )
    routes = [
        Route("/health", health),
        *sso_routes,
        Route("/api/session", session_state, methods=["GET"]),
        Route("/api/session", login, methods=["POST"]),
        Route("/api/session", logout, methods=["DELETE"]),
        Route("/api/config", api(get_config)),
        Route("/api/overview", api(overview)),
        Route("/api/sources", api(sources)),
        Route("/api/sources/preview", api(sources_preview), methods=["POST"]),
        Route("/api/sources/apply", api(sources_apply), methods=["POST"]),
        Route("/api/sources/revisions", api(sources_revisions)),
        Route("/api/sources/{source_id}/purge-content", api(purge_content), methods=["POST"]),
        Route("/api/sources/{source_id}/retire", api(retire_source), methods=["POST"]),
        Route("/api/forms", api(forms_list), methods=["GET"]),
        Route("/api/forms", api(forms_create), methods=["POST"]),
        Route("/api/forms/draft-summary", api(forms_draft_summary), methods=["POST"]),
        Route("/api/forms/{slug}", api(forms_get), methods=["GET"]),
        Route("/api/forms/{slug}", api(forms_update), methods=["PUT"]),
        Route("/api/forms/{slug}", api(forms_delete), methods=["DELETE"]),
        Route("/api/forms/{slug}/content", api(forms_content)),
        Route("/api/schedules", api(schedules)),
        Route("/api/runs", api(runs_list)),
        Route("/api/runs/{run_id}", api(run_get)),
        Route("/api/runs/{run_id}/lines", api(run_lines)),
        Route("/api/issues", api(issues)),
        Route("/api/gaps", api(gaps)),
        Route("/api/search", api(search), methods=["POST"]),
        Route("/api/entity", api(entity), methods=["POST"]),
        Route("/api/impact", api(impact), methods=["POST"]),
        Route("/api/trace", api(trace), methods=["POST"]),
        Route("/api/graph/top", api(graph_top)),
        Route("/api/graph/nodes/{entry_id}", api(graph_node)),
        Route("/api/graph/nodes/{entry_id}/relations", api(graph_relations)),
        Route("/api/graph/nodes/{entry_id}/chunks", api(graph_chunks)),
        Route("/api/check", api(check), methods=["POST"]),
        Route("/api/sync", api(sync_create), methods=["POST"]),
        Route("/api/sync/requests", api(sync_requests)),
        Route("/api/sync/requests/{request_id}", api(sync_cancel), methods=["DELETE"]),
        Route("/api/review", api(review_list)),
        Route("/api/review/{fact_key}/decision", api(review_decision), methods=["POST"]),
        Route("/{path:path}", spa, methods=["GET"]),
    ]
    async def harden(request: Request, call_next):  # noqa: ANN001
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
        )
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    app = Starlette(routes=routes)
    if services.sso is not None:
        # The flow's state -- PKCE verifier, nonce, redirect URI -- rides in
        # this signed cookie from /auth/login to /auth/callback (FR-AUTH-09).
        # Lax, because the provider's redirect back is a cross-site top-level
        # GET; Strict would withhold the cookie and break every login. The
        # cookie lives minutes, not the session's hours: it is flow state,
        # consumed by the callback, not a credential.
        from starlette.middleware.sessions import SessionMiddleware

        app.add_middleware(
            SessionMiddleware,
            secret_key=settings.session_secret,
            session_cookie="kb_admin_sso_state",
            max_age=600,
            same_site="lax",
            https_only=settings.cookie_secure,
        )
    app.add_middleware(BaseHTTPMiddleware, dispatch=harden)
    if settings.forwarded_allow_ips:
        # Behind a reverse proxy every connection comes from the proxy, so the
        # login lockout would be shared by every visitor. Believe the proxy's
        # X-Forwarded-For -- and only from the addresses an operator named.
        from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

        return ProxyHeadersMiddleware(app, trusted_hosts=settings.forwarded_allow_ips)  # type: ignore[return-value]
    return app
