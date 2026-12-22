"""Files a tool refuses when invalid, and files with a published schema (`policy/published_schemas.toml`): which
entry a path is, and whether a command CI runs validates it. Shared by schema-validation and data-wellformed."""

from __future__ import annotations

import posixpath
from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import program
from project_validator.facts.expansion import joined
from project_validator.facts.paths import directory_of


@dataclass(frozen=True, slots=True)
class Entry:
    names: tuple[str, ...]
    hooks: tuple[str, ...]
    programs: tuple[tuple[str, ...], ...]
    builtin: str
    # Where its programs read the file (see `reads_file`).
    reads: str = "anywhere"


def entries() -> tuple[Entry, ...]:
    return tuple(
        Entry(
            tuple(found["names"]),
            tuple(found.get("hooks", ())),
            tuple(tuple(argv) for argv in found.get("programs", ())),
            str(found.get("builtin", "")),
            str(found.get("reads", "anywhere")),
        )
        for found in policy_tables.load("published_schemas")["file"]
    )


def entry_for(path: str, known: Iterable[Entry]) -> Entry | None:
    """The first entry naming `path`: a name with a folder matches the whole path (globs allowed), a bare name any
    folder's file."""
    base = PurePosixPath(path).name
    return next(
        (entry for entry in known if any(fnmatchcase(path, n) if "/" in n else base == n for n in entry.names)), None
    )


def commands(facts: Facts) -> tuple[Command, ...]:
    """What CI runs that can fail it: local and advisory commands validate nothing in CI."""
    return tuple(command for command in facts.of(Command) if not command.advisory and resolved(command))


def run_in(command: Command) -> str:
    """The folder a command runs in, from the project's root ("." for the root)."""
    return posixpath.normpath(joined(command.directory, "."))


def reads_file(argv: tuple[str, ...], directory: str, path: str, reads: str) -> bool:
    """Whether a command run in `directory` reads file `path` by where it is: `anywhere` (a tool's settings, which
    apply to all it reaches); `here`, the file in its directory or above it, or in a folder it is given (`pip install
    ./sub`); `beneath`, below it too (a workspace's members)."""
    if reads == "anywhere":
        return True
    folder = directory_of(path)
    # Any word may name a folder; the program, an option or a subcommand names none that holds the file.
    given = {posixpath.normpath(posixpath.join(directory, word)) for word in argv}
    return _within(directory, folder) or folder in given or (reads == "beneath" and _within(folder, directory))


def _within(folder: str, above: str) -> bool:
    """Whether `folder` is `above` or below it (both from the project's root)."""
    return above in (".", folder) or folder.startswith(f"{above}/")


def _starts(argv: tuple[str, ...], prefix: tuple[str, ...]) -> bool:
    return program(argv) == prefix[0] and all(word in argv[1:] for word in prefix[1:])


def validated(path: str, entry: Entry, ran: Iterable[Command]) -> str:
    """What CI runs that validates `path` (a hook id, a program refusing an invalid file where it reads it,
    check-jsonschema naming it), or ""."""
    for command in ran:
        argv, directory = resolved(command), run_in(command)
        if argv[0] in entry.hooks:
            return argv[0]
        if any(_starts(argv, prefix) for prefix in entry.programs) and reads_file(argv, directory, path, entry.reads):
            return program(argv)
        # Naming the file, or a glob matching it (`.github/ISSUE_TEMPLATE/*.yml`).
        if program(argv) == "check-jsonschema" and any(
            path.endswith(word) or fnmatchcase(path, word.removeprefix("./")) for word in argv[1:]
        ):
            return "check-jsonschema"
    return ""


__all__ = ["Entry", "commands", "entries", "entry_for", "reads_file", "run_in", "validated"]
