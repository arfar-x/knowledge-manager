"""The operator's front door: `kb <command>` (or `python -m kb <command>`).

The contract is the one a scriptable CLI wants:
**exactly one JSON document on stdout, and exit 0 for any handled outcome,
including a reported error.** A human reads it with `jq`, a script parses it,
and neither has to distinguish "the tool failed" from "the tool reported a
failure" by exit code archaeology.

Unhandled means unhandled: a genuine bug still raises and exits non-zero. What
is handled is everything an operator can act on -- no database, a bad argument,
an id that doesn't exist.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from kb.config import MissingSetting, Settings
from kb.domain.entry import EntryType
from kb.domain.merge import Override
from kb.domain.visibility import Caller, SourceAccess


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kb",
        description="The knowledge catalog: what knowledge exists, and where it lives.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    search = sub.add_parser("search", help="Search the catalog and print ranked hits.")
    search.add_argument(
        "--query",
        action="append",
        required=True,
        metavar="TEXT",
        help="Repeatable. Pass the question in the user's language and the key terms in "
        "the other one; the rankings are fused.",
    )
    search.add_argument("--type", action="append", choices=[t.value for t in EntryType],
                        help="Repeatable. Restrict to these entry types.")
    search.add_argument("--tag", action="append", metavar="TAG", help="Repeatable.")
    search.add_argument("--limit", type=int, help="Maximum hits (default: SEARCH_DEFAULT_LIMIT).")

    get = sub.add_parser("get", help="One entry in full, by id.")
    get.add_argument("--id", required=True)
    get.add_argument("--offset", type=int, default=0,
                     help="Where to start reading a kept document's text (its next_offset).")

    override = sub.add_parser("override", help="Record or remove a human correction.")
    override_sub = override.add_subparsers(dest="override_command", required=True)
    override_set = override_sub.add_parser("set", help="Correct or exclude one entry.")
    override_set.add_argument("--id", required=True, help="The entry to correct.")
    override_set.add_argument("--title", metavar="LANG=TEXT", action="append",
                              help="Repeatable, e.g. --title en='Refund policy'.")
    override_set.add_argument("--summary", metavar="LANG=TEXT", action="append", help="Repeatable.")
    override_set.add_argument("--keyword", metavar="WORD", action="append",
                              help="Repeatable. Replaces the generated keywords entirely.")
    override_set.add_argument("--tag", metavar="TAG", action="append",
                              help="Repeatable. Replaces the generated tags entirely.")
    override_set.add_argument("--owner-team")
    override_set.add_argument("--exclude", action="store_true",
                              help="Keep this entry out of search without touching the source.")
    override_set.add_argument("--note", help="Why -- for whoever reads this in six months.")
    override_clear = override_sub.add_parser("clear", help="Remove an override, restoring generated text.")
    override_clear.add_argument("--id", required=True)

    gaps = sub.add_parser("gaps", help="Searches that found nothing, most frequent first.")
    gaps.add_argument("--limit", type=int, default=20)

    sync = sub.add_parser("sync", help="Bring the catalog in line with one configured source.")
    sync.add_argument("--source", required=True, metavar="ID", help="A source id from sources.yaml.")
    sync.add_argument("--mode", choices=["full", "incremental"], default="full",
                      help="full lists everything (and detects deletions); incremental asks only "
                           "for what changed since the stored checkpoint.")
    sync.add_argument("--dry-run", action="store_true",
                      help="Read the source and report what would change. Writes nothing, "
                           "summarizes nothing, and does not advance the checkpoint.")
    sync.add_argument("--force", action="store_true",
                      help="Re-summarize every document this run sees even if its content hash "
                           "is unchanged. For recovering entries a since-fixed summarizer defect "
                           "left undescribed -- costs a model call per document, same as a first "
                           "run, not just the ones that actually changed.")

    sub.add_parser("sources", help="The configured sources, and whether each is enabled.")

    discover = sub.add_parser(
        "discover", help="Propose sources from what the connected systems contain."
    )
    discover.add_argument("--write", action="store_true",
                          help="Append the candidates to sources.yaml (disabled, for review). "
                               "Without it, they are only printed.")

    sub.add_parser(
        "check",
        help="Is every dependency actually usable: the database, the summarizer endpoint, "
             "the source configuration.",
    )

    sub.add_parser(
        "init",
        help="Prepare a deployment: database roles, schema, grants, and the source "
             "configuration file if it is missing. Idempotent; run it on every upgrade.",
    )
    sub.add_parser("status", help="What the catalog contains, and whether it looks healthy.")

    graph = sub.add_parser("graph", help="The derived graph layer.")
    graph_sub = graph.add_subparsers(dest="graph_command", required=True)
    graph_sub.add_parser(
        "rebuild",
        help="Recompute the edge layer from the extraction cache, in one transaction. "
             "The ops path after a vocabulary or chunking change (D-8). Chunk rows "
             "survive: they are the documents' own text and cannot be recomputed "
             "without the sources -- sync a source to refresh them.",
    )

    code = sub.add_parser("code", help="The code layer: repositories' structure, facts, decisions.")
    code_sub = code.add_subparsers(dest="code_command", required=True)
    code_sub.add_parser(
        "rebuild",
        help="Recompute the code graph from the stored maps, in one transaction. "
             "The ops path after a migration or an extraction change. Facts and "
             "decisions survive: they are the human lens over the layer and cannot "
             "be recomputed -- sync a source to re-extract the maps.",
    )
    return parser


def _localized(pairs: Sequence[str] | None, flag: str) -> dict[str, str] | None:
    """`--title en=Refund` -> {"en": "Refund"}."""
    if not pairs:
        return None
    parsed: dict[str, str] = {}
    for pair in pairs:
        language, separator, text = pair.partition("=")
        if not separator or not language.strip() or not text.strip():
            raise _Reportable("bad_argument", f"{flag} expects LANG=TEXT, got {pair!r}")
        parsed[language.strip()] = text
    return parsed


class _Reportable(Exception):
    """Something the operator can fix, to be printed as a structured error."""

    def __init__(self, kind: str, message: str, **extra: Any) -> None:
        self.payload = {"error": {"type": kind, "message": message, **extra}}
        super().__init__(message)


def _run(args: argparse.Namespace) -> dict[str, Any]:
    from kb import container as container_module

    try:
        settings = Settings.from_env()
    except MissingSetting as exc:
        raise _Reportable(
            "missing_setting", f"{exc.variable} is not set", variable=exc.variable
        ) from exc
    except ValueError as exc:
        raise _Reportable("invalid_setting", str(exc)) from exc

    try:
        container = container_module.build(settings)
    except Exception as exc:  # psycopg.OperationalError and friends
        # The operator's most common failure by far: the database isn't up, or
        # the DSN is wrong. Say which, rather than printing a driver traceback.
        raise _Reportable("database_unavailable", str(exc).strip()) from exc

    try:
        return _dispatch(args, container)
    finally:
        container.close()


def _dispatch(args: argparse.Namespace, container: Any) -> dict[str, Any]:
    if args.command == "search":
        result = container.search.execute(
            args.query,
            types=[EntryType(t) for t in args.type] if args.type else None,
            tags=args.tag,
            limit=args.limit,
            caller=Caller.operator_tool(),  # an operator tool sees every source (FR-VIS-12)
        )
        return {
            "queries": list(result.queries),
            "notes": list(result.notes),
            "hits": [
                {
                    "id": hit.entry.id,
                    "type": hit.entry.type.value,
                    "title": dict(hit.entry.title),
                    "summary": dict(hit.entry.summary),
                    "owner_team": hit.entry.owner_team,
                    "tags": list(hit.entry.tags),
                    "location": hit.entry.location.model_dump(mode="json"),
                    "fetch": hit.fetch_hint,
                    "stale": hit.stale,
                    "score": round(hit.score, 6),
                }
                for hit in result.hits
            ],
        }

    if args.command == "get":
        view = container.get_entry.execute(args.id, offset=args.offset, caller=Caller.operator_tool())
        if view is None:
            raise _Reportable("not_found", f"no entry with id {args.id!r}", id=args.id)
        return {
            "entry": view.entry.model_dump(mode="json"),
            "fetch": view.fetch_hint,
            "stale": view.stale,
            "hidden": view.hidden,
            "content": view.content.model_dump(mode="json") if view.content else None,
        }

    if args.command == "override":
        if args.override_command == "clear":
            container.store.clear_override(args.id)
            return {"cleared": args.id}
        override = Override(
            entry_id=args.id,
            title=_localized(args.title, "--title"),
            summary=_localized(args.summary, "--summary"),
            keywords=tuple(args.keyword) if args.keyword is not None else None,
            tags=tuple(args.tag) if args.tag is not None else None,
            owner_team=args.owner_team,
            exclude=args.exclude,
            note=args.note,
        )
        container.store.set_override(override)
        return {"override": override.model_dump(mode="json", exclude_none=True)}

    if args.command in {"sync", "sources", "discover"}:
        return _sources_command(args, container)

    if args.command == "gaps":
        return {"gaps": container.store.top_misses(limit=args.limit)}

    if args.command == "check":
        return _check(container)

    if args.command == "init":
        return _init(container)

    if args.command == "status":
        return container.store.status()

    if args.command == "graph":
        if container.graph is None:  # pragma: no cover -- build() always wires it
            raise _Reportable("unavailable", "the graph layer is not wired")
        if args.graph_command == "rebuild":
            report = container.graph.rebuild_all()
            return {
                "rebuilt": {
                    "entries": report.entries,
                    "edges": report.edges,
                    "skipped": report.skipped,
                }
            }
        raise _Reportable("unknown_command", f"no such graph command: {args.graph_command!r}")

    if args.command == "code":
        if container.code_graph is None:  # pragma: no cover -- build() always wires it
            raise _Reportable("unavailable", "the code layer is not wired")
        if args.code_command == "rebuild":
            report = container.code_graph.rebuild_all()
            return {
                "rebuilt": {
                    "projects": report.projects,
                    "nodes": report.nodes,
                    "edges": report.edges,
                    "skipped": report.skipped,
                }
            }
        raise _Reportable("unknown_command", f"no such code command: {args.code_command!r}")

    raise _Reportable("unknown_command", f"no such command: {args.command!r}")


def _init(container: Any) -> dict[str, Any]:
    """`kb init`. Needs the owner's DSN (`DATABASE_URL`) and the passwords the
    other roles will be given; says which one is missing rather than guessing."""
    from pathlib import Path

    from kb.adapters.outbound.provisioning import provision
    from kb.config import ProvisionSettings

    try:
        wanted = ProvisionSettings.from_env()
    except MissingSetting as exc:
        raise _Reportable("missing_setting", f"{exc.variable} is not set", variable=exc.variable) from exc
    try:
        return provision(
            container.store,
            reader_password=wanted.reader_password,
            admin_password=wanted.admin_password,
            sources_file=Path(container.settings.sources_file),
        )
    except RuntimeError as exc:
        raise _Reportable("init_failed", str(exc)) from exc


def _check(container: Any) -> dict[str, Any]:
    """Every dependency, and whether it is actually usable.

    Run before a first sync, and when the catalog is behaving oddly: each of
    these fails quietly otherwise. A missing summarizer produces entries with
    no summaries; an unreadable source config stops the scheduler with nothing
    but a log line.
    """
    from pathlib import Path

    from kb.container import build_summarizer
    from kb.sources_config import ConfigError, load

    settings = container.settings
    report: dict[str, Any] = {"ready": True, "checks": {}}

    def record(name: str, ok: bool, **detail: Any) -> None:
        report["checks"][name] = {"ok": ok, **detail}
        if not ok:
            report["ready"] = False

    try:
        status = container.store.status()
        # `.get`, not `[...]`: a check that itself raises on a missing key
        # reports "the database is down" when the database is fine.
        record(
            "database",
            True,
            entries=status.get("entries", {}),
            migrations=status.get("migrations", []),
        )
    except Exception as exc:
        record("database", False, error=str(exc).strip())

    if not settings.summarizer_configured:
        record(
            "summarizer",
            False,
            error="OPENAI_BASE_URL and OPENAI_MODEL are not both set",
            consequence="documents are catalogued under their real titles but undescribed, "
                        "and cross-language search will not work",
        )
    else:
        summarizer = build_summarizer(settings)
        result = summarizer.check()
        record(
            "summarizer",
            bool(result.get("ok")),
            **{k: v for k, v in result.items() if k != "ok"},
            authenticated=bool(settings.summarizer_api_key),
        )

    try:
        config = load(Path(settings.sources_file))
        enabled = [source.id for source in config.enabled_sources()]
        record(
            "sources",
            bool(enabled) and config.approved,
            approved=config.approved,
            approved_from=config.approved_from,
            enabled=enabled,
            configured=[source.id for source in config.sources],
            error=None if enabled else "no source is enabled -- nothing will be catalogued",
        )
    except ConfigError as exc:
        record("sources", False, error=str(exc))

    return report


def _sources_command(args: argparse.Namespace, container: Any) -> dict[str, Any]:
    from pathlib import Path

    from kb.adapters.outbound import discovery
    from kb.config import process_environment
    from kb.adapters.outbound.source_factory import MissingCredential, build_source
    from kb.sources_config import ConfigError, NotApproved, load

    if args.command == "discover":
        candidates = discovery.discover_all(process_environment())
        payload: dict[str, Any] = {
            "candidates": [
                {"id": c.id, "kind": c.kind, "found": c.size} for c in candidates
            ]
        }
        if args.write:
            path = Path(container.settings.sources_file)
            added, skipped = discovery.merge_into(path, candidates)
            payload |= {"file": str(path), "added": added, "already_configured": skipped}
            # Said plainly, because the next question is always "why is nothing
            # being synced?".
            payload["next"] = f"edit {path}: set `enabled: true` on the sources you want"
        return payload

    from pathlib import Path

    try:
        config = load(Path(container.settings.sources_file))
    except ConfigError as exc:
        raise _Reportable("bad_source_config", str(exc)) from exc

    if args.command == "sources":
        return {
            "file": container.settings.sources_file,
            "approved": config.approved,
            # Where the value came from, so an environment override is never
            # invisible to somebody reading their file and wondering.
            "approved_from": config.approved_from,
            "sources": [
                {
                    "id": source.id,
                    "kind": source.kind,
                    "enabled": source.enabled,
                    "mechanisms": config.mechanisms_for(source).model_dump(exclude_none=True),
                    # Shown per source because turning it on shares the
                    # source's full text with every catalog user (spec C6).
                    "raw_content": config.content_policy_for(source).model_dump(),
                }
                for source in config.sources
            ],
        }

    # sync
    try:
        config.require_approved()
    except NotApproved as exc:
        raise _Reportable("not_approved", str(exc)) from exc

    # FR-CFG-09: a summarizer that answers /models but doesn't actually honor
    # response_format/system on a real completion would otherwise only be
    # discovered after this run catalogued every document undescribed. Skipped
    # for --dry-run (which promises no model calls) and when no summarizer is
    # configured at all (NullSummarizer's deliberate, already-reported degraded
    # mode -- not a defect to refuse over).
    if not args.dry_run and container.settings.summarizer_configured:
        from kb.container import build_summarizer

        summarizer_check = build_summarizer(container.settings).check()
        if not summarizer_check.get("ok"):
            raise _Reportable(
                "summarizer_incapable",
                "the configured summarizer failed its structured-output check "
                "(see `kb check` for details) -- refusing to sync rather than "
                "cataloguing every document undescribed",
                detail=summarizer_check,
            )

    try:
        source_config = config.source(args.source)
    except ConfigError as exc:
        raise _Reportable("unknown_source", str(exc)) from exc
    if not source_config.enabled:
        raise _Reportable(
            "source_disabled",
            f"source {source_config.id!r} is disabled in {container.settings.sources_file}",
        )
    try:
        source = build_source(source_config)
    except MissingCredential as exc:
        raise _Reportable("missing_credential", str(exc), variables=list(exc.variables)) from exc
    except NotImplementedError as exc:
        raise _Reportable("unsupported_source", str(exc)) from exc

    from kb.application.use_cases.sync_source import Mode

    mode = Mode(args.mode)
    checkpoint = container.store.get_checkpoint(source.source_id)

    # The denominator when the source can say it up front (FR-SRC-09): a full
    # pass, or an incremental one with nothing recorded to compare against.
    # A source that cannot say -- or fails while trying -- leaves it None and
    # the run proceeds; the total is a convenience, never a dependency.
    docs_total: int | None = None
    if mode is Mode.FULL or checkpoint is None:
        try:
            docs_total = source.estimate_total()
        except Exception:
            docs_total = None

    def report_progress(index: int, document) -> None:
        # One updating line on stderr -- stdout stays exactly the single JSON
        # document the rest of this module promises: a running count, the
        # current item, and the total when the source stated one.
        label = document.title or document.external_id
        line = f"\r{args.source}: syncing #{index}"
        line += f"/{docs_total}" if docs_total else ""
        line += f" -- {label[:60]}"
        print(line.ljust(100), end="", file=sys.stderr, flush=True)

    from kb.application.ports.knowledge_source import SourceDocument
    from kb.application.use_cases.run_recorder import LineCollector, RunRecorder
    from kb.domain.runs import RunStatus, Trigger

    # FR-CLI-06: a run from here leaves the same record as a scheduled one --
    # the console's "what ran, and who started it" has no blind spot for the
    # CLI. `getattr`: a container without history simply records nothing.
    recorder = RunRecorder(getattr(container, "runs", None), container.clock)
    mechanism = "full_scrape" if mode is Mode.FULL else "incremental"
    run_id = recorder.begin(
        source_id=source.source_id,
        mechanism=mechanism,
        triggered_by=Trigger.CLI,
        mode=mode.value,
        dry_run=args.dry_run,
        forced=args.force,
        docs_total=docs_total,
    )
    # The run's own log (FR-ADM-23), beside the progress line on stderr: the
    # console's run detail reads these, nobody reads a container's stdout.
    collect = LineCollector(getattr(container, "runs", None), run_id)
    flags = " ".join(flag for flag, on in (("dry run", args.dry_run), ("forced", args.force)) if on)
    recorder.note(
        run_id, f"start: {mechanism} of {source.source_id}" + (f" ({flags})" if flags else "")
    )

    def report(index: int, document: SourceDocument) -> None:
        report_progress(index, document)
        collect(f"#{index} -- {document.title or document.external_id}")
    # SIGTERM kills a Python process without unwinding; turn it into an exit so
    # the run below is closed rather than left `running`.
    import signal

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        if not args.dry_run:
            # The source's row must exist before its entries do (FR-VIS-03).
            from kb.sources_config import FORM_SOURCE_ID

            container.store.apply_visibility(
                {**config.visibility(), FORM_SOURCE_ID: SourceAccess()}, at=container.clock.now()
            )
        report = container.sync.execute(
            source,
            mode=mode,
            dry_run=args.dry_run,
            force=args.force,
            checkpoint=checkpoint,
            on_progress=report,
            content=config.content_policy_for(source_config),
            vocabulary=config.vocabulary_for(source_config),
        )
    except Exception as exc:  # the source is unreachable, auth failed, ...
        collect(f"failed: {str(exc).strip() or type(exc).__name__}")
        collect.flush()
        recorder.end(run_id, error=str(exc).strip() or type(exc).__name__)
        raise _Reportable("source_unavailable", str(exc).strip()) from exc
    except BaseException:
        # Ctrl-C, or SIGTERM from a container stopping: not an error to report,
        # and not a failure either -- the run must not stay `running`, and the
        # verdict must not count it: a run that never ended blocks every later
        # sync of this source, and an interrupted one is not a broken source.
        collect.flush()
        recorder.end(
            run_id,
            status=RunStatus.INTERRUPTED,
            error="interrupted: the command was stopped before it finished",
        )
        raise
    finally:
        print(file=sys.stderr)  # end the progress line before anything else prints

    for item in report.rejected:
        collect(f"rejected {item}")
    collect(
        f"done: seen={report.seen} created={report.created} updated={report.updated} "
        f"unchanged={report.unchanged} revived={report.revived} missing={report.missing}"
    )
    collect.flush()

    recorder.end(
        run_id,
        counts=report.model_dump(
            include={
                "seen", "created", "updated", "unchanged", "revived", "missing",
                "summarized", "content_stored", "content_purged",
            }
        ),
        rejected=report.rejected,
        checkpoint=report.checkpoint,
    )
    if report.checkpoint and not args.dry_run:
        # Only after a successful run: a checkpoint advanced past a failure
        # would skip whatever that run never saw.
        container.store.set_checkpoint(source.source_id, report.checkpoint)
    return report.model_dump(mode="json")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = _run(args)
    except _Reportable as exc:
        payload = exc.payload
    print(json.dumps(payload, ensure_ascii=False, default=str))
    # Always 0 for a handled outcome, error payloads included -- see the module
    # docstring. A real bug still escapes this function and exits non-zero.
    return 0


if __name__ == "__main__":  # pragma: no cover -- exercised via `python -m kb`
    sys.exit(main())
