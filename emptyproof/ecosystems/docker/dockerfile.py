"""Whether a Dockerfile is well formed, read as BuildKit reads it.

Handles comments, continuations (with the `# escape=` character), instruction flags (`COPY --from=build`), and
heredocs, whose bodies belong to their instruction. Each instruction spans its continuations and heredocs.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from emptyproof.ecosystems.docker import DOCKERFILE
from emptyproof.facts.wellformed import ParseError, Parser, decoded
from emptyproof.parsing import Span, continued

INSTRUCTIONS = frozenset(
    {
        "ADD",
        "ARG",
        "CMD",
        "COPY",
        "ENTRYPOINT",
        "ENV",
        "EXPOSE",
        "FROM",
        "HEALTHCHECK",
        "LABEL",
        "MAINTAINER",
        "ONBUILD",
        "RUN",
        "SHELL",
        "STOPSIGNAL",
        "USER",
        "VOLUME",
        "WORKDIR",
    }
)
# A parser directive before the first instruction: `# syntax=docker/dockerfile:1`, `# escape=\``.
_DIRECTIVE = re.compile(r"^#\s*(?P<key>\w+)\s*=\s*(?P<value>\S+)\s*$")
_HEREDOC = re.compile(r"<<-?\s*(?:\"(?P<quoted>\w+)\"|'(?P<single>\w+)'|(?P<bare>\w+))")


# Instructions that take flags before their arguments.
_FLAGGED = frozenset({"ADD", "COPY", "FROM", "HEALTHCHECK", "RUN"})


@dataclass(frozen=True, slots=True)
class Flag:
    """`--name=value`, or `--name` (`value` None)."""

    name: str
    value: str | None


@dataclass(frozen=True, slots=True)
class Heredoc:
    """A heredoc (`<<EOF`; `<<-EOT` strips leading tabs): the lines up to its delimiter."""

    delimiter: str
    body: str
    strip_tabs: bool = False


@dataclass(frozen=True, slots=True)
class Instruction:
    """One instruction, continuations joined, keyword upper-cased."""

    line: int
    keyword: str
    arguments: str
    flags: tuple[Flag, ...] = ()
    heredocs: tuple[Heredoc, ...] = ()
    span: Span | None = field(default=None, compare=False)


def _comment(text: str) -> bool:
    return text.startswith("#")


def _escape_character(lines: list[str]) -> str:
    """The continuation character set by `# escape=`, else a backslash."""
    for text in lines:
        stripped = text.strip()
        if stripped and not _comment(stripped):
            break
        if (found := _DIRECTIVE.match(stripped)) and found["key"].lower() == "escape":
            return found["value"]
    return "\\"


def _skipped(line: str) -> bool:
    """Whether BuildKit skips a line between continuations: blank or a comment."""
    stripped = line.strip()
    return not stripped or _comment(stripped)


def _flags(keyword: str, rest: str) -> tuple[tuple[Flag, ...], str]:
    """The leading flags, for instructions that take them, and the remaining arguments."""
    flags = []
    while keyword in _FLAGGED and rest.startswith("--"):
        word, _, rest = rest.partition(" ")
        name, equals, value = word[2:].partition("=")
        flags.append(Flag(name, value if equals else None))
        rest = rest.lstrip()
    return tuple(flags), rest


def _heredocs(lines: list[str], index: int, arguments: str) -> tuple[tuple[Heredoc, ...], int]:
    """The heredocs `arguments` open, and the index after them; an unclosed one runs to the end of the file."""
    found = []
    for opened in _HEREDOC.finditer(arguments):
        word = opened["quoted"] or opened["single"] or opened["bare"]
        start = index
        while index < len(lines) and lines[index].strip() != word:
            index += 1
        found.append(Heredoc(word, "\n".join(lines[start:index]), strip_tabs=opened[0].startswith("<<-")))
        index = min(index + 1, len(lines))
    return tuple(found), index


def instructions(text: str) -> Iterator[Instruction]:
    """The instructions of a Dockerfile, in order, keywords upper-cased."""
    lines = text.splitlines()
    escape = _escape_character(lines)
    # BuildKit continues a line even with spaces after the escape; heredoc bodies keep theirs (`lines`).
    trimmed = [line.rstrip() for line in lines]
    index = 0
    while index < len(lines):
        if _skipped(lines[index]):
            index += 1
            continue
        first = index + 1
        pieces, index = continued(trimmed, index, escape=escape, skipped=_skipped)
        keyword, _, rest = " ".join(piece.strip() for piece in pieces).strip().partition(" ")
        keyword = keyword.upper()
        flags, arguments = _flags(keyword, rest.strip())
        heredocs: tuple[Heredoc, ...] = ()
        if keyword in ("RUN", "COPY", "ADD"):
            heredocs, index = _heredocs(lines, index, arguments)
        span = Span(first, 1, index, len(lines[index - 1]) + 1)
        yield Instruction(first, keyword, arguments, flags, heredocs, span)


def parse(_path: str, data: bytes) -> None:
    """Well formed: known instructions, each with arguments, and the first non-`ARG` one is `FROM`."""
    found = list(instructions(decoded(data)))
    if not found:
        raise ParseError("no instructions: a Dockerfile starts with FROM")
    for instruction in found:
        if instruction.keyword not in INSTRUCTIONS:
            raise ParseError(f"unknown instruction {instruction.keyword}", instruction.line, 1)
        if not instruction.arguments and not instruction.flags:
            raise ParseError(f"{instruction.keyword} has no arguments", instruction.line, 1)
    stages = [instruction for instruction in found if instruction.keyword != "ARG"]
    if not stages:
        raise ParseError("no build stage: a Dockerfile needs a FROM", found[-1].line, 1)
    if stages[0].keyword != "FROM":
        raise ParseError(f"the first instruction is {stages[0].keyword}, not FROM", stages[0].line, 1)


DOCKERFILE_PARSER = Parser(format=DOCKERFILE, parse=parse)
