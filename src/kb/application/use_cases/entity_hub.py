"""Answer "what is X?" -- the entity hub (FR-GRP-01…07).

The anchor question, from stored data alone: the question is normalized
through the same normalization search uses (FR-GRP-03), matched against the
visible entries' names, aliases and keywords, and the matching entries come
back as one hub -- facets grouped by source and owning team, each ending in
the exact call that reads the real document (FR-GRP-02).

No model, no network: a database read plus pure functions, so the hub waits
on nothing but the catalog database (FR-GRP-04, NFR-GRP-01) and keeps working
when the model endpoint is down.

Fail closed: matching runs over the entries the caller can see, so an entity
with no visible entry reads not-found -- indistinguishable from a
nonexistent one (FR-GRP-05).
"""

from __future__ import annotations

from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict

from kb.application.ports.entry_store import EntryStore
from kb.domain.entry import Entry, fetch_hint_for
from kb.domain.graph import resolve_names
from kb.domain.merge import apply_override
from kb.domain.policies import is_indexable
from kb.domain.text import normalize
from kb.domain.visibility import Caller

#: Bounds the question before it reaches the store, as every model-supplied
#: string does.
MAX_QUERY_CHARS = 500

#: Wider than any hub, on purpose: resolution matches strictly, so the
#: candidate pool only has to be generous enough that a name an alias or a
#: keyword carries is not ranked out before matching sees it.
CANDIDATE_LIMIT = 100

#: The sample a facet carries by default (FR-GRP-07): the hub is an
#: orientation call, not a catalogue listing -- the rest of a facet is one
#: `limit` away, and the facet's entry_count says what is behind the sample.
FACET_SAMPLE = 5


class FacetEntry(BaseModel):
    """One entry of a facet: what it is, and the call that reads it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: dict[str, str]
    fetch: dict[str, Any] | None = None


class Facet(BaseModel):
    """One source-and-team's slice of the entity (FR-GRP-01, FR-GRP-06)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    owner_team: str | None = None
    #: How many entries matched in this facet, before the sample -- the
    #: truth the sample is drawn from (FR-GRP-06, FR-GRP-07).
    entry_count: int
    entries: tuple[FacetEntry, ...] = ()


class EntityHubResult(BaseModel):
    """The hub: the resolved question, the names it answered to, and the
    facets. Never stored -- assembled per question from stored data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    normalized: str
    #: The aliases the matching entries answered to, besides the question
    #: itself -- what else the organization calls this thing.
    aliases: tuple[str, ...] = ()
    facets: tuple[Facet, ...] = ()

    @property
    def entry_count(self) -> int:
        return sum(facet.entry_count for facet in self.facets)

    @property
    def source_count(self) -> int:
        return len(self.facets)

    @property
    def truncated(self) -> bool:
        """True when any facet carried only a sample of its matches
        (FR-GRP-07): counts stay truthful, the listing stays bounded."""
        return any(facet.entry_count > len(facet.entries) for facet in self.facets)


class EntityHub:
    def __init__(self, store: EntryStore) -> None:
        self._store = store

    def execute(
        self, name: str, *, limit: int | None = None, caller: Caller | None = None
    ) -> EntityHubResult | None:
        """The hub for one question, or None when nothing visible names it --
        the same answer a nonexistent entity gets (FR-GRP-05)."""
        normalized = normalize(name or "")[:MAX_QUERY_CHARS]
        if not normalized:
            return None
        sample = min(limit or FACET_SAMPLE, CANDIDATE_LIMIT)

        # Candidate search is the catalog's own visibility-filtered ranking:
        # an entry the caller cannot see is never a candidate, so no facet
        # can leak through matching (FR-GRP-05).
        candidate_ids = self._store.search(
            normalized, limit=CANDIDATE_LIMIT, caller=caller or Caller.anonymous()
        )
        entries = self._store.get_many(candidate_ids)
        overrides = self._store.get_overrides(candidate_ids)
        with_content = self._store.content_ids(candidate_ids)
        visible = []
        for entry_id in candidate_ids:  # ranking order, so facets are deterministic
            entry = entries.get(entry_id)
            if entry is None or entry.deleted_at is not None:
                continue
            if not is_indexable(entry, overrides.get(entry_id)):
                continue
            visible.append((apply_override(entry, overrides.get(entry_id)), entry_id))

        matched = resolve_names(normalized, [entry for entry, _ in visible])
        if not matched:
            return None
        matched_ids = {entry.id for entry in matched}

        aliases: list[str] = []
        for entry in matched:
            for alias in entry.aliases:
                cleaned = alias.strip()
                if cleaned and normalize(cleaned) != normalized and cleaned not in aliases:
                    aliases.append(cleaned)

        grouped: dict[tuple[str, str | None], list[FacetEntry]] = {}
        order: list[tuple[str, str | None]] = []
        for entry, entry_id in visible:
            if entry.id not in matched_ids:
                continue
            key = (entry.source_id, entry.owner_team)
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(
                FacetEntry(
                    id=entry.id,
                    title=dict(entry.title),
                    # The same fetch-hint contract search results use
                    # (FR-GRP-02): the ready-made next call, or None when
                    # the client should follow the location's url.
                    fetch=fetch_hint_for(entry.id, entry.location, has_content=entry_id in with_content),
                )
            )
        facets = tuple(
            Facet(
                source_id=key[0],
                owner_team=key[1],
                entry_count=len(grouped[key]),
                entries=tuple(grouped[key][:sample]),
            )
            for key in order
        )
        return EntityHubResult(name=name, normalized=normalized, aliases=tuple(aliases), facets=facets)