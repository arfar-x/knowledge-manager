"""Name resolution: the question's name against the entries' names, both
sides through the normalization search uses (FR-GRP-03)."""

from __future__ import annotations

from kb.domain.entry import Entry, EntryType, Location
from kb.domain.graph import name_matches, resolve_names, surface_forms
from kb.domain.text import normalize


def _entry(entry_id: str, **overrides) -> Entry:
    base = dict(
        id=entry_id,
        type=EntryType.DOC,
        title={"en": "Project X"},
        location=Location(kind="url", url=f"https://example.com/{entry_id}"),
        source_id="s",
    )
    return Entry(**{**base, **overrides})


def test_surface_forms_come_from_titles_aliases_and_keywords():
    # Covers: FR-GRP-01, FR-GRP-03
    entry = _entry(
        "s:1",
        title={"en": "Project X", "fa": "پروژه\u200cایکس"},
        aliases=("projx",),
        keywords=("gateway",),
    )
    forms = surface_forms(entry)
    assert "project x" in forms
    assert "projx" in forms
    assert "gateway" in forms
    # The ZWNJ in the Persian title folds to a space by the same
    # normalization search uses -- both sides, always.
    assert "پروژه ایکس" in forms


def test_a_zwnj_query_reaches_a_zwnj_title():
    # Covers: FR-GRP-03
    # The failure this prevents: the hub answers "no" to a query written the
    # way the source writes it, in a language where that is the normal way.
    entry = _entry("s:1", title={"fa": "پروژه\u200cایکس"})
    query = normalize("پروژه ایکس")  # space instead of ZWNJ
    assert name_matches(query, surface_forms(entry))
    assert resolve_names(query, [entry]) == [entry]


def test_case_and_whitespace_do_not_matter():
    # Covers: FR-GRP-03
    entry = _entry("s:1", title={"en": "PROJECT   X"}, aliases=("  ProjX ",))
    assert surface_forms(entry) == ("project x", "projx")
    assert name_matches("project x", surface_forms(entry))
    # The query arrives normalized, as EntityHub sends it.
    assert name_matches(normalize("PROJX"), surface_forms(entry))


def test_a_whole_question_name_reaches_a_longer_title():
    # Covers: FR-GRP-01
    # "project x" must reach "Project X -- Product Overview": the query is
    # the name's whole words inside the form, not a substring of a word.
    entry = _entry("s:1", title={"en": "Project X -- Product Overview"})
    assert name_matches("project x", surface_forms(entry))


def test_a_fragment_of_a_word_resolves_to_nothing():
    # Covers: FR-GRP-01
    # "proj" is not a name; resolving it would answer questions the
    # catalog was never asked.
    entry = _entry("s:1", title={"en": "Project X"})
    assert not name_matches("proj", surface_forms(entry))
    assert resolve_names("proj", [entry]) == []


def test_an_empty_query_resolves_to_nothing():
    # Covers: FR-GRP-01
    assert not name_matches("", ["anything"])
    assert resolve_names("", [_entry("s:1")]) == []


def test_two_entries_sharing_a_name_both_resolve():
    # Covers: FR-GRP-01
    # The known collision (KG-01): grouping keeps it visible, it is not
    # silently resolved to one.
    first = _entry("s:1")
    second = _entry("j:2", source_id="jira")
    assert resolve_names("project x", [first, second]) == [first, second]


def test_resolution_keeps_the_order_the_entries_were_given():
    # Covers: FR-GRP-01
    first = _entry("s:1", title={"en": "Alpha"})
    second = _entry("s:2", title={"en": "Beta"})
    assert resolve_names("beta", [first, second]) == [second]
    assert resolve_names("alpha", [second, first]) == [first]