"""Who may see which source (spec §6.12, FR-VIS).

The rule is deliberately coarse: a source is either unrestricted, or names the
roles or groups allowed to see it -- roles first, and a source that names roles
ignores its groups (FR-VIS-13) -- and a caller either is in one of them or is
not. Nothing here knows how a caller was identified -- the front door resolves
that and hands the use cases a `Caller`.
"""

from __future__ import annotations

from typing import Iterable

from pydantic import BaseModel, ConfigDict

MAX_GROUP_LENGTH = 128


def group_problem(name: object, kind: str = "group") -> str | None:
    """Why `name` cannot be a group or role name, or None (FR-VIS-02, FR-VIS-13).

    Groups and roles follow the same shape, so one check serves both; `kind`
    only picks the word in the error message.
    """
    if not isinstance(name, str) or not name.strip():
        return f"a {kind} name must not be empty"
    if len(name) > MAX_GROUP_LENGTH:
        return f"{kind} name {name[:20]!r}... is longer than {MAX_GROUP_LENGTH} characters"
    if "," in name:
        return f"{kind} name {name!r} contains a comma"
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        return f"{kind} name {name!r} contains a control character"
    return None


class SourceAccess(BaseModel):
    """What a source declares about who may see it (spec §6.12).

    Roles gate it (FR-VIS-13): a source that names roles is visible only to a
    caller holding one of them, and its groups are then ignored for access. A
    source that names no roles falls back to the group rule (FR-VIS-06). Empty
    on both is unrestricted -- visible to every caller.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    groups: frozenset[str] = frozenset()
    roles: frozenset[str] = frozenset()


class Caller(BaseModel):
    """The groups and roles a request speaks for.

    Three kinds: anonymous (no group information -- sees unrestricted sources
    only), a member of some groups / holder of some roles, and an operator (the
    CLI, the scheduler and the admin console, which see every source: FR-VIS-12).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    groups: frozenset[str] = frozenset()
    #: Roles the request spoke with (FR-AUTH-05). A source that names roles is
    #: visible only to a caller holding one of them (FR-VIS-13); `admin` also
    #: becomes `operator` where the caller is built.
    roles: frozenset[str] = frozenset()
    operator: bool = False

    @classmethod
    def anonymous(cls) -> "Caller":
        return cls()

    @classmethod
    def operator_tool(cls) -> "Caller":
        return cls(operator=True)

    @classmethod
    def in_groups(cls, groups: Iterable[str]) -> "Caller":
        return cls(groups=frozenset(g for g in groups if group_problem(g) is None))

    def can_see(self, source: SourceAccess) -> bool:
        """The rule the SQL predicate repeats: roles gate it, else groups."""
        if self.operator:
            return True
        if source.roles:
            return bool(source.roles & self.roles)
        return not source.groups or bool(source.groups & self.groups)
