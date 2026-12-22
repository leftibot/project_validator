"""The files `git ls-files` or `find` list for another command, via xargs, `-exec` or `$(...)` (upstream #333).

A listing becomes globs plus exclusions (`-not -path`). One that cannot be followed (`find -newer`) says why, so its
reach is unknown rather than all or none. One that lists an unread part of known paths (`git diff --name-only -- src`,
a listing through `grep`) says why and keeps the paths: no file outside them is reached (upstream #787).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from project_validator.facts.arguments import after_separator, program
from project_validator.facts.paths import joined
from project_validator.facts.shell import ShellCommand, split_script


@dataclass(frozen=True, slots=True)
class Listed:
    """What a listing command lists: matched globs (none: everything), excluded patterns, or why it is `unread`:
    then it lists some of the files they leave, which ones is not known."""

    paths: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    unread: str = ""
    # Named paths that hold none of the relevant files (a missing folder, `/dev/null`): see
    # `facts.tools._Sources.named`.
    missed: tuple[str, ...] = ()


# `git ls-files` options that list tracked files unchanged, with their value counts.
_LS_FILES = {"-z": 0, "--cached": 0, "-c": 0, "--full-name": 0, "--": 0, "--exclude-standard": 0}
# `find` tests that do not filter by name or path, with their value counts.
_FIND_NEUTRAL = {"-type": 1, "-print": 0, "-print0": 0, "-maxdepth": 1, "-mindepth": 1, "-xtype": 1, "-follow": 0}
_FIND_NAMES = frozenset({"-name", "-iname"})
_FIND_PATHS = frozenset({"-path", "-wholename", "-ipath"})


# Commands that only reorder or deduplicate piped lines.
_ORDERING = frozenset({"sort", "uniq"})


# Commands that only drop piped lines: what one lets through is part of what it is given.
_NARROWING = frozenset({"grep", "egrep", "fgrep"})
# Stands between a listing's words and those of the first command that narrows it (see `source`).
_PIPE = "|"


def source(piped: tuple[tuple[str, ...], ...]) -> tuple[str, ...]:
    """The command a pipeline's output comes from, skipping ordering commands (`find …` in `find … | sort`); `()` if
    none or compound. Commands that only drop lines (`find … | grep -v x`) are skipped too, and the first of them
    follows the command's words after a `|`."""
    narrowing: tuple[str, ...] = ()
    for before in reversed(piped):
        if before and before[0] in _ORDERING:
            continue
        if program(before) in _NARROWING:
            narrowing = before
            continue
        return (*before, _PIPE, *narrowing) if narrowing else before
    return narrowing


def _unread(argv: tuple[str, ...]) -> Listed:
    return Listed(unread=f"the files `{' '.join(argv)}` lists")


def _ls_files(argv: tuple[str, ...], directory: str) -> Listed:
    patterns = []
    for word in argv[2:]:
        if word in _LS_FILES:
            continue
        if word.startswith("-"):
            return _unread(argv)  # `-m`, `--others`, `--deleted`: a subset by git state
        patterns.append(joined(directory, word))
    return Listed(paths=tuple(dict.fromkeys(patterns)) if "." not in patterns else ())


# `find` words that only group or join tests.
_FIND_GROUPING = frozenset({"(", ")", "-o", "-or", "-a", "-and"})


def _find(argv: tuple[str, ...], directory: str) -> Listed:
    words = list(argv[1:])
    roots = []
    while words and not words[0].startswith(("-", "!", "(")):
        roots.append(joined(directory, words.pop(0)))
    tests = _find_tests(words)
    if tests is None:
        return _unread(argv)
    names, excluded = tests
    roots = roots or ["."]
    if not names:
        return Listed(paths=() if "." in roots else tuple(roots), excluded=_excluded(excluded, directory))
    globs = [name if root == "." else f"{root}/{name}" for root in roots for name in names]
    return Listed(paths=tuple(dict.fromkeys(globs)), excluded=_excluded(excluded, directory))


def _find_tests(words: list[str]) -> tuple[list[str], list[str]] | None:
    """The `-name` globs and `-not -path` exclusions of a `find` expression; None for any other test (`-newer`)."""
    names: list[str] = []
    excluded: list[str] = []
    negated = False  # pragma: no mutate (None is false too)
    while words:
        word = words.pop(0)
        if word in _FIND_GROUPING:
            continue
        if word in ("!", "-not"):
            negated = True
            continue
        if word in _FIND_NEUTRAL:
            del words[: _FIND_NEUTRAL[word]]
        elif word in _FIND_NAMES and words and not negated:
            names.append(words.pop(0))
        elif word in _FIND_PATHS and words and negated:
            excluded.append(words.pop(0))
        else:
            return None
        negated = False  # pragma: no mutate (None is false too)
    return names, excluded


def _excluded(patterns: list[str], directory: str) -> tuple[str, ...]:
    """`-path` patterns as project patterns; `*/x/*` also matches at the top (find prints `./x/…`)."""
    found: list[str] = []
    for pattern in patterns:
        found.append(joined(directory, pattern))
        if pattern.startswith("*/"):
            found.append(joined(directory, pattern[2:]))
    return tuple(dict.fromkeys(found))


def _changed(argv: tuple[str, ...], directory: str) -> Listed:
    """`git diff --name-only`: some of the files under the paths it names, any file if it names none.

    Its paths are the words after `--`. Without it, they are the words from the first that ends in `/`, which no
    revision does; before one, a word may be a revision.
    """
    words = argv[2:]
    if "--" in words:
        paths = list(after_separator(words))
    else:
        first = next((at for at, word in enumerate(words) if word.endswith("/")), len(words))
        paths = [word for word in words[first:] if not word.startswith("-")]
    paths = [joined(directory, path) for path in paths]
    return replace(_unread(argv), paths=tuple(paths) if "." not in paths else ())


def listed(argv: tuple[str, ...], directory: str) -> Listed:
    """What `argv` run in `directory` lists; only `git ls-files`, `find` and `git diff --name-only` are followed. Of
    a listing a command narrows (see `source`), the files left are not known."""
    if _PIPE in argv:
        found = listed(argv[: argv.index(_PIPE)], directory)
        return replace(found, unread=found.unread or _unread(argv[argv.index(_PIPE) + 1 :]).unread)
    if argv[:2] == ("git", "ls-files"):
        return _ls_files(argv, directory)
    if argv[:1] == ("find",):
        return _find(argv, directory)
    if argv[:2] == ("git", "diff") and "--name-only" in argv:
        return _changed(argv, directory)
    return _unread(argv) if argv else Listed(unread="no files")


def substituted(word: str, directory: str = ".") -> Listed | None:
    """What a command substitution word (`$(git ls-files '*.sh')`, backquotes) lists; None if not one."""
    if word.startswith("$(") and word.endswith(")") and not word.startswith("$(("):
        inner = word[2:-1]
    elif len(word) > 1 and word.startswith("`") and word.endswith("`"):
        inner = word[1:-1]
    else:
        return None
    commands = [found for found in split_script(inner) if isinstance(found, ShellCommand) and not found.nested]
    if len(commands) != 1 + len(commands[-1].piped if commands else ()):
        return Listed(unread=f"the files `{inner}` lists")  # not a single pipeline: not followed
    last = commands[-1]
    return listed(source((*last.piped, last.argv)), directory)


__all__ = ["Listed", "listed", "source", "substituted"]
