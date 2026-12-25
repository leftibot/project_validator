"""Link checking as a tool aspect: a run fails on a broken link in the documentation (e.g. lychee, Sphinx
`linkcheck`)."""

from __future__ import annotations

from collections.abc import Iterable

from project_validator.facts import Setting
from project_validator.facts.tools import Claim, Run, Tool, aspect_tool, provided

LINKS = "links"
CHECKED = "checked"


def link_checker(*, name: str, languages: frozenset[str], how: str, checks: Claim, reads: tuple[str, ...] = ()) -> Tool:
    """A link checker for documentation in `languages` (generator formats): `how` to run it."""
    return aspect_tool(LINKS, CHECKED, name=name, languages=languages, how=how, claims=checks, reads=reads)


def links_checked(*, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(LINKS, CHECKED, read=read, heuristic=heuristic)


__all__ = ["CHECKED", "LINKS", "link_checker", "links_checked"]
