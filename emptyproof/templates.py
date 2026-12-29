"""Templates: text with references to values (`$CC`, `$(CFLAGS)`, `{posargs}`), substituted by one rule.

Each language's reference form is a `Syntax`: a pattern whose `name` group (or groups starting `name`) names the
value, with an optional `default` group (tox's `{posargs:tests}`). It parses text into a `Template` of literals and
`Reference`s. An unknown reference stays as written, for the reader to interpret. `SHELL` (`$NAME`, `${NAME}`) is
shared by GitLab CI and GitHub's `env`; other syntaxes live with their readers. CMake's nested, per-build references
are read by `build_systems.cmake.values`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Reference:
    """A reference: its name, the text as written, and its default, if any."""

    name: str
    written: str
    default: str | None = None


type Part = str | Reference
type Lookup = Callable[[Reference], str | None]


@dataclass(frozen=True, slots=True)
class Template:
    parts: tuple[Part, ...]

    @property
    def references(self) -> tuple[Reference, ...]:
        return tuple(part for part in self.parts if isinstance(part, Reference))

    @property
    def whole(self) -> Reference | None:
        """The reference that is the whole text, if any."""
        return self.leading if len(self.parts) == 1 else None

    @property
    def leading(self) -> Reference | None:
        """The reference the text starts with, if any (a command whose program is a variable)."""
        return self.parts[0] if self.parts and isinstance(self.parts[0], Reference) else None

    def substituted(self, lookup: Lookup) -> str:
        """The text with each known reference replaced by its value."""
        return "".join(part if isinstance(part, str) else _value(part, lookup) for part in self.parts)


def _value(reference: Reference, lookup: Lookup) -> str:
    value = lookup(reference)
    return reference.written if value is None else value


@dataclass(frozen=True, slots=True)
class Syntax:
    """How a language writes a reference (see the module's documentation)."""

    pattern: re.Pattern[str]

    def parse(self, text: str) -> Template:
        parts: list[Part] = []
        at = 0
        for match in self.pattern.finditer(text):
            if match.start() > at:
                parts.append(text[at : match.start()])
            parts.append(self._reference(match))
            at = match.end()
        if at < len(text):
            parts.append(text[at:])
        return Template(tuple(parts))

    def _reference(self, match: re.Match[str]) -> Reference:
        groups = match.groupdict()
        name = next(value for key, value in groups.items() if key.startswith("name") and value is not None)
        return Reference(name, match[0], groups.get("default"))

    def substituted(self, text: str, lookup: Lookup, *, rounds: int = 1) -> str:
        """`text` substituted up to `rounds` times, for languages whose values hold references (make's `A = $(B)`)."""
        for _ in range(rounds):
            expanded = self.parse(text).substituted(lookup)
            if expanded == text:
                break
            text = expanded
        return text


def known(values: Mapping[str, str]) -> Lookup:
    """A lookup of `values` by name."""
    return lambda reference: values.get(reference.name)


# The shell's references: `$NAME`, `${NAME}`, and an array's elements `${NAME[@]}` (named `NAME[@]`). Its groups, in
# order, are the braced and the bare name.
SHELL = Syntax(re.compile(r"\$(?:\{(?P<name>[A-Za-z_]\w*(?:\[@\])?)\}|(?P<name_bare>[A-Za-z_]\w*))"))


__all__ = ["SHELL", "Lookup", "Reference", "Syntax", "Template", "known"]
