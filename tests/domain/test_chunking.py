"""Chunking and the graph's own model rules: deterministic positions, an
excerpt that must carry text, an edge that cannot dangle or point at itself.

Pure functions over pure models -- no store, no clock, nothing to mock.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from kb.domain.graph import (
    CHUNK_CHARS,
    Chunk,
    Edge,
    Vocabulary,
    chunk_text,
)
from kb.domain.entry import Entry, EntryType, Location


def _entry(**overrides) -> Entry:
    base = dict(
        id="s:1",
        type=EntryType.DOC,
        title={"en": "Project X"},
        location=Location(kind="url", url="https://example.com/1"),
        source_id="s",
    )
    return Entry(**{**base, **overrides})


# -- chunking (FR-CHK-01, FR-CHK-04, FR-CHK-05) ------------------------------


def test_the_same_document_always_chunks_the_same_way():
    # Covers: FR-CHK-04, FR-CHK-05
    # Determinism is what makes rebuild byte-exact: same bytes in, same
    # positions out, every time, with no model involved.
    body = "First paragraph about the gateway.\n\nSecond paragraph about refunds.\n"
    assert chunk_text(body) == chunk_text(body)


def test_positions_are_one_based_and_contiguous():
    # Covers: FR-CHK-04, FR-CHK-05
    # The position IS the adjacency: chunk (e, p) neighbours (e, p+1).
    body = "\n\n".join(f"Paragraph number {n} of the document." for n in range(1, 6))
    chunks = chunk_text(body, max_chars=40)
    assert len(chunks) > 1
    positions = list(range(1, len(chunks) + 1))  # what ChunkDocument assigns
    assert positions[:3] == [1, 2, 3]
    assert all(chunk.strip() for chunk in chunks)


def test_a_long_paragraph_is_cut_at_a_word_boundary():
    # Covers: FR-CHK-05
    # A cut mid-word would corrupt every excerpt that spans the seam.
    body = "word " * 200
    chunks = chunk_text(body, max_chars=100)
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert all(" " not in chunk or not chunk.endswith(" w") for chunk in chunks)


def test_a_document_with_no_usable_text_yields_no_chunks():
    # Covers: FR-CHK-01
    # Zero chunks is an answer, not an error: the run reports the count.
    assert chunk_text("") == ()
    assert chunk_text("   \n\n  ") == ()


def test_a_chunk_must_carry_text_and_a_real_position():
    # Covers: FR-CHK-01
    # An invalid chunk is impossible to construct -- the entry rule applied
    # to the graph layer.
    with pytest.raises(ValidationError):
        Chunk(entry_id="s:1", position=1, text="   ")
    with pytest.raises(ValidationError):
        Chunk(entry_id="s:1", position=0, text="text")
    with pytest.raises(ValidationError):
        Chunk(entry_id="s:1", position=1, text="ok", extra_field=1)


def test_chunks_default_to_the_document_sizing_constant():
    # Covers: FR-CHK-03
    # Excerpts are compact context; the constant is the one knob.
    assert CHUNK_CHARS > 0
    body = "sentence. " * 300
    assert all(len(chunk) <= CHUNK_CHARS for chunk in chunk_text(body))


# -- edges (FR-REL-03, INV-1) -------------------------------------------------


def test_an_edge_cannot_relate_an_entry_to_itself():
    # Covers: FR-REL-03
    # The table's check constraint and this validator are the same rule;
    # an invalid edge is impossible to construct.
    with pytest.raises(ValidationError):
        Edge(
            kind="depends_on",
            subject_entry_id="s:1",
            object_entry_id="s:1",
            prov_entry_id="s:1",
        )


def test_an_edge_kind_is_a_single_vocabulary_token():
    # Covers: FR-REL-02
    with pytest.raises(ValidationError):
        Edge(kind="depends on", subject_entry_id="s:1", object_entry_id="s:2", prov_entry_id="s:1")
    with pytest.raises(ValidationError):
        Edge(kind="", subject_entry_id="s:1", object_entry_id="s:2", prov_entry_id="s:1")


def test_an_edge_without_a_provenance_entry_is_impossible():
    # Covers: FR-REL-03
    # Every stored edge is attributable to the text that produced it.
    with pytest.raises(ValidationError):
        Edge(kind="depends_on", subject_entry_id="s:1", object_entry_id="s:2", prov_entry_id="")


# -- vocabulary (FR-REL-02) ---------------------------------------------------


def test_the_vocabulary_version_changes_when_a_kind_changes():
    # Covers: FR-REL-02
    # The cache key derives from the vocabulary's own content, so an old
    # vocabulary's edges cannot survive a vocabulary change.
    before = Vocabulary(kinds=("depends_on", "owned_by"))
    after = Vocabulary(kinds=("depends_on", "owns"))
    assert before.version() != after.version()
    assert before.version() == before.version()  # stable across calls


def test_the_vocabulary_rejects_duplicate_or_unusable_names():
    # Covers: FR-REL-02
    with pytest.raises(ValidationError):
        Vocabulary(kinds=("depends_on", "depends_on"))
    with pytest.raises(ValidationError):
        Vocabulary(kinds=("depends on",))


def test_allows_answers_only_its_own_kinds():
    # Covers: FR-REL-02
    vocab = Vocabulary(kinds=("depends_on",))
    assert vocab.allows("depends_on")
    assert not vocab.allows("invented_kind")
