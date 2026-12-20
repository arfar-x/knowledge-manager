"""The MCP front door: read-only tools over HTTP.

`kb_search` finds which documents answer a question; `kb_get` reads one entry
(and, for sources that keep it, the document's text); `kb_entity` answers
"what is X?" from stored data alone; `kb_related` returns one entry's typed
relations as bounded context. All return a structured
error instead of raising: a client that gets `{"error": {...}}` can tell its user
the catalog is unavailable and carry on, where an exception would fail the whole
turn over a search that was only ever meant to add context.

**Who is asking** is decided by the `resolve_caller` function handed to
`build_app`; the default resolves everyone to "anonymous", which sees only the
sources that name no group (spec §6.12). Handed an `auth` provider (FR-AUTH),
the front door verifies each request's bearer token before any tool runs, and
the resolver maps the verified claims to a caller. Without one there is no
authentication, so the server binds to loopback unless told otherwise -- put it
behind something that authenticates before exposing it.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

import uvicorn
from fastmcp import FastMCP
from fastmcp.server.auth import AuthProvider

from kb.container import Container
from kb.domain.entry import EntryType
from kb.domain.visibility import Caller

logger = logging.getLogger("kb.mcp")

INSTRUCTIONS = """\
The catalog of what knowledge exists and where it lives.

It holds pointers and summaries. Search it to find out *which* document answers
a question, then read that document with the tool named in the result's `fetch`
field -- the summary is a pointer, not a source. For some sources the catalog
also keeps each document's full text; for those, `fetch` names `kb_get`, which
returns the text page by page.

Every search carries the question twice: as the user wrote it (`queries`) and
rewritten in the catalog's language (`catalog_queries`, required). Documents are
catalogued only in that language, so a question that reaches the catalog in
another one finds nothing; the rankings of both are combined.

The graph tools may be the first call: `kb_entity` answers "what is X?" from
stored data, `kb_related` returns one entry's typed relations, `kb_impact`
answers "what breaks if I change this?" -- the code graph's blast radius of a
route, endpoint or symbol -- and `kb_trace` answers "what happens when X?" --
one event or path through services, topics and teams. Each hop of either walk
carries its evidence. The doors are independent -- a graph miss never requires
a search, and a search never requires a graph call.
"""


#: fastmcp takes only a docstring's summary line as the tool description, so
#: anything a model must know to call the tool correctly is passed explicitly
#: here. (Per-argument help still comes from the docstring's Args section,
#: which does reach the schema.)
def search_description(languages: tuple[str, ...]) -> str:
    """The `kb_search` description, naming the languages this catalog is written in."""
    catalog = " and ".join(languages)
    return f"""\
Find which documents answer a question, and where they live.

Returns hits with a `fetch` field naming the tool and arguments that read the
real document -- always read it before answering; a catalog summary is a
pointer, not a source. That tool is sometimes `kb_get` itself, for documents
whose full text the catalog keeps. A hit marked `stale` may have an
out-of-date summary, but the document itself is always current.

The catalog is written in: {catalog}. Always pass `queries` (the question in the
user's own words and language) AND `catalog_queries` (the same question
rewritten in {catalog}, including the key terms, names and synonyms you would
expect in a document). Both are searched and the rankings combined. If the
user already wrote in {catalog}, repeat the question there. A search without
`catalog_queries` is refused: a question in another language finds nothing.

Hits are lean pointers -- identity, title, tags and the fetch hint, no
summaries -- so a search costs little context. If no title picks a winner,
escalate in order: search again with refined terms, `kb_get` the most likely
hit, or call again with `include_summary` to read summaries for the top few.
Pass `language` to narrow titles to one language; leave it out for every
language the entry has.

Hits may carry `relations`: a few edges touching them -- the anchoring hit,
the kind, its direction from that hit, and the other side's id and title --
a preview of how the results connect. `kb_related` goes deeper into one
entry; `relations` never carries content.
"""


GET_DESCRIPTION = """\
Everything the catalog knows about one entry, by its id -- and, for sources
that keep it, the document's own text.

When the result has `content`, answer from `content.text`: it is the real
document, not a summary. It comes in pages; if `content.next_offset` is set
and you need more, call again with `offset` set to it. If `content.truncated`
is true the catalog holds only the start of the document -- say so, and give
the entry's `location.url` for the rest. When `content` is null, read the
document with the tool named in `fetch`, or point the user to `location.url`.
"""

ENTITY_DESCRIPTION = """\
Ask about one thing -- a project, system, product, topic or term -- and get
what the catalog holds about it, from stored data alone.

Returns one entity hub: the resolved name, the other names the thing answers
to (aliases), and facets of the entries describing it, grouped by source and
owning team. Every facet entry carries a `fetch` field naming the call that
reads the real document -- follow it before answering from a summary.

Facets list a bounded sample of their entries; a facet's `entry_count` says
how many matched in total and `truncated` flags when a facet was sampled.
Pass `limit` for a larger sample, or refine with `kb_search` when you need
specifics.

Use this as the FIRST call when the question is about one named thing; it
needs no search before it. A not-found result means the catalog does not
know that name -- try `kb_search` with the question as the user phrased it.
"""

RELATED_DESCRIPTION = """\
What relates to one entry: its typed relations, as bounded context.

Returns the entry's neighbours -- each with its relation kind, direction,
the entry whose text made the claim (provenance), and a `fetch` hint for
the other side -- plus the entry's own positioned excerpts. Neighbours come
in pages: `limit` per call, `offset` to start where the previous page's
`next_offset` pointed; `next_offset` is null on the last page, so walking
it reproduces the full list. Neighbours are claims extracted from documents
during sync, never live facts: follow the fetch hint or `kb_get` to read the
real document before relying on a claim. An edge appears only when both of
its entries are visible to you.
"""

IMPACT_DESCRIPTION = """\
What breaks if you change one thing: the structural blast radius of a route
path, endpoint or symbol, over the code graph.

Returns the resolved target(s), then every consumer found climbing outward --
each hop marked direct (level 1) or transitive, with the relation and the
evidence of the edge that connects it -- and the same hops grouped per
project with that project's system entry and owning team. Caps bound the
climb; `truncated` says when one did. A hop is a stored claim with evidence
pointing at the real code, not live truth: follow the evidence or `kb_get`
the project's entry before relying on a hop. A target matching nothing, or
nothing you can see, reads not_found.
"""

TRACE_DESCRIPTION = """\
What happens when X: one event, topic or path traced through services,
topics and teams, from stored data alone.

`direction` defaults to `downstream` (what consumes or relays it onward);
pass `upstream` to climb to what produces or raises it. Returns an ordered
chain of hops -- each a node with its owning project and team, the relation
that connects it, the evidence of every hop, and the live facts naming it
with their conditions. A chain crossing a visibility boundary stops there:
a stopped chain means the trace reached its end -- or a boundary it cannot
show. Each hop is stored evidence, not live truth: follow it or `kb_get`
the project's entry before relying on it. A start matching nothing, or
nothing you can see, reads not_found.
"""


#: Decides who a request speaks for. Called once per tool call, and must not
#: raise -- anything it cannot decide is `Caller.anonymous()`.
CallerResolver = Callable[[], Caller]


def build_app(
    container: Container,
    languages: tuple[str, ...] = ("en",),
    *,
    resolve_caller: CallerResolver = Caller.anonymous,
    auth: AuthProvider | None = None,
) -> FastMCP:
    app = FastMCP(name="kb", instructions=INSTRUCTIONS, auth=auth)

    def caller() -> Caller:
        try:
            return resolve_caller()
        except Exception:  # noqa: BLE001 - fail closed, not fail the search
            logger.warning("could not resolve the caller; treating the request as anonymous")
            return Caller.anonymous()

    @app.tool(description=search_description(languages))
    def kb_search(
        queries: list[str],
        catalog_queries: list[str],
        types: list[str] | None = None,
        tags: list[str] | None = None,
        limit: int | None = None,
        include_summary: bool = False,
        language: str | None = None,
    ) -> dict[str, Any]:
        """Find which documents answer a question.

        Args:
            queries: The question in the user's own words and language (one
                or more phrasings).
            catalog_queries: REQUIRED. The same question rewritten in the
                catalog's language (named in this tool's description), with
                its key terms, names and synonyms. Repeat the question if the
                user already wrote in that language.
            types: Optional filter: doc, spec, product, system, team, person,
                term.
            tags: Optional filter on an entry's tags.
            limit: Maximum number of results.
            include_summary: Return each hit's summary. Off by default: hits
                are lean pointers. Ask only when the titles alone cannot pick
                an answer.
            language: Return titles in this language only, e.g. "en". Leave
                out to get every language the entry has.

        Returns hits with a `fetch` field naming the tool and arguments that
        read the real document. Always read that document before answering from
        a summary. A hit marked `stale` may have an out-of-date summary; the
        document itself is always current.
        """
        catalog_queries = [q for q in catalog_queries if q and q.strip()]
        if not catalog_queries:
            return {
                "error": {
                    "type": "bad_argument",
                    "message": (
                        "catalog_queries is required: pass the same question rewritten in "
                        f"the catalog's language ({' and '.join(languages)}), then search again."
                    ),
                }
            }
        try:
            parsed_types = [EntryType(t) for t in types] if types else None
        except ValueError as exc:
            return {"error": {"type": "bad_argument", "message": str(exc)}}
        try:
            result = container.search.execute(
                [*queries, *catalog_queries], types=parsed_types, tags=tags, limit=limit, caller=caller()
            )
        except Exception as exc:  # database down, connection dropped, ...
            logger.exception("kb_search failed")
            return {"error": {"type": "catalog_unavailable", "message": str(exc).strip()}}
        payload: dict[str, Any] = {
            "hits": [
                hit.tool_payload(include_summary=include_summary, language=language)
                for hit in result.hits
            ],
            "queries": list(result.queries),
            "notes": list(result.notes),
        }
        if result.relations:
            # Omitted when empty: the lean payload stays lean (FR-SRCH-14).
            payload["relations"] = [relation.model_dump() for relation in result.relations]
        return payload

    @app.tool(description=GET_DESCRIPTION)
    def kb_get(id: str, offset: int = 0) -> dict[str, Any]:
        """Everything the catalog knows about one entry, by its id.

        Args:
            id: An entry id, as returned by `kb_search`.
            offset: Where in the document's text to start reading, for the
                next page of a long document: pass the previous result's
                `content.next_offset`. Leave at 0 for the first page.

        Returns the entry, its `fetch` hint and, for a source that keeps
        documents' text, one page of it in `content` (null otherwise).
        """
        try:
            view = container.get_entry.execute(id, offset=offset, caller=caller())
        except Exception as exc:
            logger.exception("kb_get failed")
            return {"error": {"type": "catalog_unavailable", "message": str(exc).strip()}}
        if view is None:
            return {"error": {"type": "not_found", "message": f"no entry with id {id!r}"}}
        return {
            "entry": view.entry.model_dump(mode="json"),
            "fetch": view.fetch_hint,
            "stale": view.stale,
            "hidden": view.hidden,
            "content": view.content.model_dump(mode="json") if view.content else None,
        }

    @app.tool(description=ENTITY_DESCRIPTION)
    def kb_entity(name: str, limit: int | None = None) -> dict[str, Any]:
        """What the catalog holds about one thing, by name.

        Args:
            name: The thing to ask about -- a project, system, product,
                topic or term, as the asker phrased it.
            limit: Maximum entries per facet (default a bounded sample);
                each facet's entry_count says how many matched in total.

        Returns the entity hub: resolved name, aliases, and facets of
        entries grouped by source and owning team, each with its title and
        the `fetch` call that reads the real document. A not-found result
        means the catalog does not know the name; try `kb_search` with the
        question as the user phrased it.
        """
        try:
            hub = container.entity_hub.execute(name, limit=limit, caller=caller())
        except Exception as exc:  # database down, connection dropped, ...
            logger.exception("kb_entity failed")
            return {"error": {"type": "catalog_unavailable", "message": str(exc).strip()}}
        if hub is None:
            return {
                "error": {
                    "type": "not_found",
                    "message": (
                        f"the catalog does not know {name!r}; try kb_search with the "
                        "question as the user phrased it"
                    ),
                }
            }
        return {
            "name": hub.name,
            "normalized": hub.normalized,
            "aliases": list(hub.aliases),
            "entry_count": hub.entry_count,
            "source_count": hub.source_count,
            # The hub is an orientation call: facets carry a bounded sample
            # and the true counts, so a common name costs a page, not a
            # catalogue (FR-GRP-07).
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

    @app.tool(description=RELATED_DESCRIPTION)
    def kb_related(
        id: str,
        kinds: list[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, Any]:
        """What relates to one entry, as bounded context.

        Args:
            id: An entry id, as returned by `kb_search` or `kb_entity`.
            kinds: Optional restriction to these relation kinds from the
                configured vocabulary.
            limit: Maximum number of neighbours per page; the store caps
                regardless.
            offset: Where to start reading the neighbours -- the previous
                page's `next_offset`. Leave at 0 for the first page.

        Returns the entry, its neighbours (kind, direction, provenance and
        a fetch hint for the other side) and its own positioned excerpts.
        Neighbours are claims extracted from documents: read the real
        document before relying on one.
        """
        try:
            view = container.related.execute(
                id, kinds=kinds, limit=limit, offset=offset, caller=caller()
            )
        except Exception as exc:
            logger.exception("kb_related failed")
            return {"error": {"type": "catalog_unavailable", "message": str(exc).strip()}}
        if view is None:
            return {"error": {"type": "not_found", "message": f"no entry with id {id!r}"}}
        return {
            "entry": view.entry,
            "fetch": view.fetch,
            "neighbors": [n.model_dump(mode="json") for n in view.neighbors],
            "chunks": [dict(c) for c in view.chunks],
            "next_offset": view.next_offset,
        }

    @app.tool(description=IMPACT_DESCRIPTION)
    def kb_impact(target: str, depth: int | None = None, limit: int | None = None) -> dict[str, Any]:
        """What breaks if you change one thing: the code graph's blast radius.

        Args:
            target: A route path (`/v1/...`), an endpoint or a symbol name,
                as the asker phrased it.
            depth: How many hops to climb; the store caps regardless.
            limit: Maximum results; the store caps regardless.

        Returns the resolved targets and every consumer found, each hop with
        its connecting edge's relation and evidence, grouped per project with
        the owning team when the catalog holds one. Each hop is stored
        evidence, not live truth: read the code or the project's entry before
        acting on it. A not-found result means nothing matches, or nothing
        the caller can see.
        """
        try:
            answers = container.impact.execute(
                target, caller=caller(), depth=depth, limit=limit
            )
        except Exception as exc:  # database down, connection dropped, ...
            logger.exception("kb_impact failed")
            return {"error": {"type": "catalog_unavailable", "message": str(exc).strip()}}
        return answers.tool_payload()

    @app.tool(description=TRACE_DESCRIPTION)
    def kb_trace(start: str, direction: str | None = None) -> dict[str, Any]:
        """What happens when one event, topic or path fires: the trace through
        services, topics and teams.

        Args:
            start: An event name, a topic, or a route path -- the point the
                asker asks from.
            direction: `downstream` (default: what consumes or relays it
                onward) or `upstream` (what produces or raises it).

        Returns the ordered chain of hops -- each with its owning project and
        team, the relation and the evidence that connect it, and the live
        facts naming it. A chain crossing a visibility boundary stops there.
        Each hop is stored evidence, not live truth. A not-found result means
        nothing matches, or nothing the caller can see.
        """
        try:
            answers = container.trace.execute(
                start, caller=caller(), direction=direction or "downstream"
            )
        except ValueError as exc:  # the direction is not a direction
            return {"error": {"type": "bad_argument", "message": str(exc)}}
        except Exception as exc:  # database down, connection dropped, ...
            logger.exception("kb_trace failed")
            return {"error": {"type": "catalog_unavailable", "message": str(exc).strip()}}
        return answers.tool_payload()

    return app


async def serve(app: FastMCP, host: str, port: int) -> None:  # pragma: no cover -- served, not tested
    server = uvicorn.Server(
        uvicorn.Config(
            app.http_app(path="/mcp", transport="http"),
            host=host, port=port, log_level="info", lifespan="on",
        )
    )
    await server.serve()


def main() -> None:  # pragma: no cover -- the container's entrypoint
    import asyncio

    from kb.config import Settings
    from kb.container import build, build_mcp_auth

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    auth, resolve_caller = build_mcp_auth(settings)
    app = build_app(
        build(settings), settings.summary_languages, resolve_caller=resolve_caller, auth=auth
    )
    logger.info("kb mcp server listening on %s:%s/mcp", settings.mcp_host, settings.mcp_port)
    asyncio.run(serve(app, settings.mcp_host, settings.mcp_port))


if __name__ == "__main__":  # pragma: no cover
    main()
