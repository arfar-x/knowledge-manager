"""Who may see which source: the pure rule behind FR-VIS."""

from __future__ import annotations

from kb.domain.visibility import Caller, SourceAccess, group_problem


def test_group_names_follow_the_rules():
    # Covers: FR-VIS-02
    assert group_problem("product") is None
    assert group_problem("Team A/b") is None
    for bad in ("", "  ", "a,b", "x" * 129, "bell\x07", None):
        assert group_problem(bad), repr(bad)


def test_a_source_is_visible_when_unrestricted_or_a_group_is_shared():
    # Covers: FR-VIS-06
    member = Caller.in_groups(["eng", "ops"])
    assert member.can_see(SourceAccess()) and Caller.anonymous().can_see(SourceAccess())
    assert member.can_see(SourceAccess(groups=["product", "eng"]))
    assert not member.can_see(SourceAccess(groups=["product"]))
    assert not Caller.anonymous().can_see(SourceAccess(groups=["eng"]))


def test_operator_tools_see_every_source():
    # Covers: FR-VIS-12
    assert Caller.operator_tool().can_see(SourceAccess(groups=["anything"]))
    assert Caller.operator_tool().can_see(SourceAccess(roles=["anything"]))


def test_roles_gate_a_source_and_outrank_its_groups():
    # Covers: FR-VIS-13
    holder = Caller(roles=["editor"])
    # A source that names roles is visible only to a caller holding one of them.
    assert holder.can_see(SourceAccess(roles=["editor"]))
    assert not Caller.anonymous().can_see(SourceAccess(roles=["editor"]))
    # Its groups are ignored for access: a group member without the role cannot
    # see it, and the role holder can see it without sharing the group.
    gated = SourceAccess(groups=["eng"], roles=["editor"])
    assert not Caller.in_groups(["eng"]).can_see(gated)
    assert holder.can_see(gated)
    # Empty roles fall back to the group rule (FR-VIS-06).
    assert Caller.in_groups(["eng"]).can_see(SourceAccess(groups=["eng"], roles=[]))