"""Whether the project's data files parse, using each format's `Parser`. The `wellformed` question and its policy
judge."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from emptyproof import policy_tables
from emptyproof.components import known
from emptyproof.core import Project
from emptyproof.facts import Fact, Facts
from emptyproof.parsing import ParseError

# Larger files are not parsed but recorded as unread.
MAX_SIZE: int = policy_tables.load("limits")["files"]["most_parsed_bytes"]
NESTED_MESSAGE = "nested too deeply to read"


type Parse = Callable[[str, bytes], None]


def decoded(data: bytes) -> str:
    """A file's bytes as UTF-8 text (a BOM allowed); `ParseError` if not UTF-8."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ParseError(f"not UTF-8 ({error.reason} at byte {error.start})") from error


@dataclass(frozen=True, slots=True, kw_only=True)
class Parser:
    """How one format's files are checked for well-formedness.

    `parse(path, data)` raises `ParseError` where `data` is malformed; `path` may change the rules (a `tsconfig.json`
    allows comments).
    """

    format: str
    parse: Parse
    # Binary formats (images, archives) are never templates.
    binary: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class DataFile(Fact):
    """A data file and whether it parses.

    `problem` says why not (None when it parses), at `line`:`column` if known. `role` matters because a test suite's
    data may be malformed on purpose.
    """

    format: str
    role: str = "product"
    problem: str | None = None
    line: int | None = None
    column: int | None = None
    # Why the file was not parsed: too large, or a template.
    unread: str | None = None

    @property
    def path(self) -> str:
        return self.origin.path


# A build-substituted placeholder (`@GIT_BRANCH@`): a file with one that does not parse is a template, not malformed.
_PLACEHOLDER = re.compile(rb"@[A-Z][A-Z0-9_]*@")
# Other template signs (upstream #473): a word in its name, or a line opening a template block.
_TEMPLATES = policy_tables.load("templates")
_TEMPLATE_WORDS = frozenset(_TEMPLATES["names"]["words"])
_TEMPLATE_BLOCK = re.compile(
    rb"^[ \t]*(" + b"|".join(re.escape(opener.encode()) for opener in _TEMPLATES["blocks"]["openers"]) + rb")", re.M
)


def known_parsers() -> tuple[Parser, ...]:
    """Every parser a profile or plugin defines."""
    return known(Parser)


def parsed_formats() -> frozenset[str]:
    """The formats the known parsers read (computed on demand, as plugins add parsers)."""
    return frozenset(parser.format for parser in known_parsers())


def _parsed(project: Project, parser: Parser, found: DataFile) -> DataFile:
    """`found` with its parse result; templates are not parsed."""
    if found.role == "template":
        return replace(found, unread="a template, rendered before it is read")
    if project.size(found.path) > MAX_SIZE:
        return replace(found, unread=f"larger than {MAX_SIZE >> 20} MiB")
    data = project.read_bytes(found.path)
    try:
        parser.parse(found.path, data)
    except ParseError as error:
        if not parser.binary and (template := _template(found.path, data)):
            return replace(found, unread=template)
        return replace(found, problem=error.message, line=error.line, column=error.column)
    except RecursionError:
        return replace(found, problem=NESTED_MESSAGE)
    return found


def _template(path: str, data: bytes) -> str | None:
    """Why an unparsable file is a template, or None."""
    if _PLACEHOLDER.search(data):
        return "a template (its @NAME@ placeholders are substituted before it is read)"
    if not _TEMPLATE_WORDS.isdisjoint(PurePosixPath(path).name.lower().split(".")[1:]):
        return "a template (its name says so), rendered before it is read"
    if block := _TEMPLATE_BLOCK.search(data):
        return f"a template (a line opens a template block, `{block[1].decode()}`), rendered before it is read"
    return None


def data_file_facts(project: Project, facts: Facts, parsers: Iterable[Parser]) -> Iterator[DataFile]:
    """Each non-vendored project file in a format one of `parsers` reads, parsed."""
    from emptyproof.facts.structure import SourceFile  # structure reads the profiles, which define parsers

    by_format = {parser.format: parser for parser in parsers}
    for source in facts.of(SourceFile):
        parser = by_format.get(source.language or "")
        if parser is not None and not source.vendored:
            yield _parsed(project, parser, DataFile(origin=source.origin, format=parser.format, role=source.role))


__all__ = [
    "MAX_SIZE",
    "NESTED_MESSAGE",
    "DataFile",
    "Parse",
    "ParseError",
    "Parser",
    "data_file_facts",
    "decoded",
    "known_parsers",
    "parsed_formats",
]
