"""Tool ignore files in .gitignore syntax (`.eslintignore`, `.prettierignore`) (upstream #333, #477).

A pattern with no slash except a trailing one matches anywhere below the file; others are anchored at it. Negated
patterns (`!keep.js`) are skipped: they exclude nothing.
"""

from __future__ import annotations

from collections.abc import Iterator

from emptyproof.facts import Setting
from emptyproof.facts.settings import SettingsReader, settings
from emptyproof.facts.tools import ANCHORED, GLOB, Scoping

# Setting keys: patterns that match anywhere below, and patterns anchored at the file.
ANYWHERE, HERE = "anywhere", "here"


def split_patterns(patterns: Iterator[str], *, gitignore: bool) -> Iterator[tuple[str, tuple[str, ...]]]:
    """The patterns as (key, patterns); `**/` ones, and with `gitignore` slash-free ones, match anywhere."""
    anywhere: list[str] = []
    here: list[str] = []
    for written in patterns:
        pattern = written.strip()
        if not pattern or pattern.startswith(("#", "!")):
            continue
        if pattern.startswith("**/"):
            anywhere.append(pattern.removeprefix("**/"))
        elif gitignore and "/" not in pattern.rstrip("/"):
            anywhere.append(pattern)
        else:
            here.append(pattern.removeprefix("/"))
    for key, found in ((ANYWHERE, anywhere), (HERE, here)):
        if found:
            yield key, tuple(found)


def ignore_file(reader: str, file: str, name: str) -> SettingsReader:
    """A reader of the ignore file `file`, giving its patterns as settings `name` (see `ignored_by`)."""

    def read(path: str, text: str) -> Iterator[Setting]:
        return settings(name, path, split_patterns(iter(text.splitlines()), gitignore=True))

    return SettingsReader(name=reader, files=(file,), read=read)


def ignored_by(name: str, tools: tuple[str, ...]) -> tuple[Scoping, Scoping]:
    """How the patterns in settings `name` scope runs of `tools`."""
    return (
        Scoping(tools=tools, settings=name, excludes=(ANYWHERE,), how=GLOB),
        Scoping(tools=tools, settings=name, excludes=(HERE,), how=ANCHORED),
    )


__all__ = ["ANYWHERE", "HERE", "ignore_file", "ignored_by", "split_patterns"]
