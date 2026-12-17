"""The derived graph layer's rules (specs/009-knowledge-graph).

Pure models and pure functions: chunking, the fixed vocabulary, name
resolution over entry surface forms, and the shapes that make an invalid
edge impossible to construct -- the same "validation at the boundary" rule
the entry follows (FR-ENT-06), applied to graph data.

The graph is derived, full stop: every value here is rebuilt from entries
at sync time, and nothing in here is hand-edited. The hub is computed per
question and never stored; what is stored is chunks, edges and the
extraction cache -- three derived tables beside the catalog.
"""

from __future__ import annotations

import hashlib
import re
from typing import Iterable, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .entry import Entry
from .text import normalize

#: Target size of one chunk, in characters. Short on purpose: retrieval
#: returns excerpts as compact context (FR-CHK-03), never whole documents.
CHUNK_CHARS = 400

_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


class Chunk(BaseModel):
    """One short excerpt of one document's body, kept in the graph layer
    only, never in the entry (FR-CHK-01).

    The 1-based `position` IS the adjacency (FR-CHK-04, FR-CHK-05): chunk
    (e, p) neighbours (e, p+1), so no stored adjacency row can drift from
    the positions it duplicates.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_id: str = Field(min_length=1)
    position: int = Field(ge=1)
    text: str

    @field_validator("text")
    @classmethod
    def _text_is_an_excerpt(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a chunk must carry text")
        return value


class Edge(BaseModel):
    """One relation between two entries, with provenance (FR-REL-03).

    Both endpoints are entry ids resolved before storage, never names
    (FR-REL-07), so no edge can dangle. A self-edge and a duplicate
    `(kind, subject, object, prov)` claim are rejected here and by the
    table's unique key alike: an invalid edge is impossible to construct.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    subject_entry_id: str = Field(min_length=1)
    object_entry_id: str = Field(min_length=1)
    #: The entry whose text produced the edge.
    prov_entry_id: str = Field(min_length=1)
    #: The chunk position within the provenance entry, when extraction ran
    #: from a chunk (FR-REL-03).
    prov_position: int | None = Field(default=None, ge=1)

    @field_validator("kind")
    @classmethod
    def _kind_is_a_name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(char.isspace() for char in value):
            raise ValueError("an edge kind must be a single token from the vocabulary")
        return value

    @model_validator(mode="after")
    def _not_a_self_edge(self) -> "Edge":
        if self.subject_entry_id == self.object_entry_id:
            raise ValueError("an edge cannot relate an entry to itself")
        return self


class Triple(BaseModel):
    """One relation as the model stated it -- names, not ids, and possibly
    outside the vocabulary. Untrusted input: parsed and validated before
    anything else happens to it, and rejected triple by triple (FR-REL-02,
    FR-REL-04; constitution III)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    subject: str = Field(min_length=1)
    object: str = Field(min_length=1)
    #: The chunk position the claim was read from, when the model reported
    #: one. Kept as given; validated below, not trusted.
    prov_position: int | None = Field(default=None, ge=1)
    #: Catalog entry ids, when the model linked an endpoint to one of the
    #: candidates extraction offered it (FR-REL-10). Checked against the
    #: candidate set and the catalog before use; a name is never trusted.
    subject_id: str | None = None
    object_id: str | None = None


class Vocabulary(BaseModel):
    """The fixed list of relation kinds the extractor may emit, configured
    with the sources (FR-REL-02). Configuration, not data: a triple outside
    this is rejected and counted, never stored.

    `version()` derives the cache key part from the vocabulary's own content,
    so changing a kind invalidates every cached extraction automatically --
    old-kind edges cannot survive a vocabulary change (FR-REL-08).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Bumped when the extraction prompt changes shape, so cached results
    #: from the old prompt are not served under the new one. v2 offers the
    #: model a candidate list and reads linked ids (FR-REL-10).
    prompt_version: str = "v2"
    kinds: tuple[str, ...] = ()
    entity_types: tuple[str, ...] = ()

    @field_validator("kinds", "entity_types")
    @classmethod
    def _names_are_usable(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            name = name.strip()
            if not name or any(char.isspace() for char in name) or len(name) > 64:
                raise ValueError("vocabulary names are single tokens of at most 64 characters")
        if len(set(value)) != len(value):
            raise ValueError("the vocabulary lists a name more than once")
        return tuple(name.strip() for name in value)

    def allows(self, kind: str) -> bool:
        return kind in self.kinds

    def version(self) -> str:
        """A stable id for this vocabulary plus prompt: the extraction cache
        key part (FR-REL-08)."""
        payload = "\n".join(
            [self.prompt_version, *self.kinds, *self.entity_types]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


class Extraction(BaseModel):
    """One document's validated model output, stored keyed by what produced
    it -- the `entry_content` pattern one layer over (FR-REL-08). Stored
    after validation, never raw model text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_id: str = Field(min_length=1)
    content_hash: str
    vocab_version: str
    #: Validated, endpoint-resolved edges -- what a cache hit restores.
    triples: tuple[Edge, ...] = ()
    model: str = ""
    #: Triples rejected by vocabulary or endpoint resolution -- counted and
    #: reported, never stored (FR-REL-02, FR-REL-07).
    rejected_count: int = Field(default=0, ge=0)


def chunk_text(body: str, *, max_chars: int = CHUNK_CHARS) -> tuple[str, ...]:
    """Split a document body into positioned excerpts, deterministically
    (FR-CHK-01, FR-CHK-05).

    Paragraph boundaries are preferred; a paragraph longer than `max_chars`
    is cut at the last word boundary that fits. No usable text yields no
    chunks -- the run reports the count, not an error (spec, edge cases).
    """
    chunks: list[str] = []
    buffer = ""
    for paragraph in _PARAGRAPH_BREAK.split(body or ""):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > max_chars:
            if buffer:
                chunks.append(buffer)
                buffer = ""
            cut = paragraph.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            chunks.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        if not buffer:
            buffer = paragraph
        elif len(buffer) + 1 + len(paragraph) <= max_chars:
            buffer = f"{buffer} {paragraph}"
        else:
            chunks.append(buffer)
            buffer = paragraph
    if buffer:
        chunks.append(buffer)
    return tuple(chunks)


def surface_forms(entry: Entry) -> tuple[str, ...]:
    """The normalized names an entry answers to: its titles, aliases and
    keywords. Both sides of every name comparison go through the same
    normalization search uses (FR-GRP-03), so ZWNJ folding and case behave
    identically in both doors."""
    forms: list[str] = []
    candidates: list[str] = [
        *entry.title.values(),
        *entry.aliases,
        *entry.keywords,
    ]
    for candidate in candidates:
        normalized = normalize(candidate or "")
        if normalized and normalized not in forms:
            forms.append(normalized)
    return tuple(forms)


def name_matches(query_norm: str, forms: Iterable[str]) -> bool:
    """Does the normalized question name resolve against these normalized
    surface forms? An exact form, or the query as whole words inside one --
    "project x" reaches "Project X -- Product Overview", "proj" reaches
    nothing, and a bare "x" only reaches a form that has it as a word."""
    if not query_norm:
        return False
    padded = f" {query_norm} "
    for form in forms:
        if query_norm == form or (len(query_norm) >= 2 and padded in f" {form} "):
            return True
    return False


def resolve_names(query_norm: str, entries: Iterable[Entry]) -> list[Entry]:
    """The entries whose surface forms the question names, in the order the
    entries were given. More than one is normal -- two distinct things that
    share a name merge into one hub, the known gap KG-01; grouping keeps
    the collision visible."""
    return [entry for entry in entries if name_matches(query_norm, surface_forms(entry))]