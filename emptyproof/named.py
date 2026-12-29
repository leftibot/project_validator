"""The repository file, `.emptyproof.toml`: the code the project names auxiliary, test data or vendored
(docs/rules.md, section 3).

Each entry is an exact file or directory with a reason (for vendored code, its upstream); wildcards are refused, since
one silently exempts product code. Auxiliary code is judged in the reduced tier; test data and vendored code are not
judged, and vendored code still counts as committed third-party code.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from emptyproof.facts.manifests import load_toml

FILE_NAME = ".emptyproof.toml"
# The file's name before the rename (#956): refused, with the name to give it, so its entries are not lost unseen.
OLD_FILE_NAME = ".project_validator.toml"
_TABLES = {"auxiliary": "auxiliary", "test-data": "test_data", "vendored": "vendored"}
_LABELS = {"auxiliary": "auxiliary", "test_data": "test data", "vendored": "vendored"}
_WILDCARDS = frozenset("*?[]{}")
# Shown beside a list given by option, which a scored result does not rest on.
COMMAND_LINE = "given on the command line, not from the repository"


def named_entry(path: object, reason: object) -> str:
    """`tools (a generator run by hand)`: a repository file entry, as the ledger and the about section show it."""
    return f"{path} ({reason})"


def named_option(option: object, names: Iterable[object]) -> str:
    """`--auxiliary tools/ docs/: given on the command line, not from the repository`."""
    return f"{option} {' '.join(map(str, names))}: {COMMAND_LINE}"


@dataclass(frozen=True, slots=True)
class Named:
    """The repository file's entries: path -> reason."""

    auxiliary: Mapping[str, str] = field(default_factory=dict)
    test_data: Mapping[str, str] = field(default_factory=dict)
    vendored: Mapping[str, str] = field(default_factory=dict)


def read_named(root: Path) -> Named:
    """The repository file's entries; `ValueError` for a file that cannot be read or an entry that is not allowed."""
    if (root / OLD_FILE_NAME).is_file():
        raise ValueError(f"{OLD_FILE_NAME}: emptyproof reads {FILE_NAME} now; rename the file")
    path = root / FILE_NAME
    if not path.is_file():
        return Named()
    try:
        # "UTF-8" is the same codec; None differs only off UTF-8 locales.
        text = path.read_text(encoding="utf-8")  # pragma: no mutate
        document = load_toml(text)
    except (OSError, ValueError) as error:  # UnicodeDecodeError and TOMLDecodeError are ValueErrors
        raise ValueError(f"{FILE_NAME}: {error}") from error
    if unknown := sorted(set(document) - set(_TABLES)):
        raise ValueError(f"{FILE_NAME}: unknown table {', '.join(unknown)}; only {', '.join(_TABLES)}")
    found = {attribute: _entries(root, table, document.get(table, {})) for table, attribute in _TABLES.items()}
    _disjoint(found)
    return Named(**found)


def _disjoint(found: Mapping[str, Mapping[str, str]]) -> None:
    """Refuse a path named in two tables."""
    tables = list(found.items())
    for at, (first, entries) in enumerate(tables):
        for second, others in tables[at + 1 :]:
            if both := sorted(set(entries) & set(others)):
                raise ValueError(f"{FILE_NAME}: {', '.join(both)} named both {_LABELS[first]} and {_LABELS[second]}")


def _entries(root: Path, table: str, entries: object) -> dict[str, str]:
    if not isinstance(entries, dict):
        raise ValueError(f"{FILE_NAME}: [{table}] must be a table of paths and reasons")
    return {_path(root, table, name): _reason(table, name, reason) for name, reason in entries.items()}


def _path(root: Path, table: str, name: str) -> str:
    """`name` as a project path, refusing a wildcard, an absolute or outside path, or one that does not exist."""
    where = f"{FILE_NAME} [{table}] {name!r}"
    if _WILDCARDS & set(name):
        raise ValueError(f"{where}: no wildcards; name each file or directory")
    path = PurePosixPath(name.strip("/"))
    if name.startswith("/") or not name.strip("/") or ".." in path.parts or path.parts[0] == ".":
        raise ValueError(f"{where}: give a path relative to the project root, inside it")
    if not (root / path).exists():
        raise ValueError(f"{where}: no such file or directory")
    return str(path)


def _reason(table: str, name: str, reason: object) -> str:
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"{FILE_NAME} [{table}] {name!r}: give the reason as a non-empty string")
    return reason.strip()


__all__ = ["COMMAND_LINE", "FILE_NAME", "Named", "named_entry", "named_option", "read_named"]
