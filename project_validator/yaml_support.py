"""PyYAML support: required, but imported here so a missing install is reported cleanly, not a crash."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from types import ModuleType
from typing import Any

from project_validator import policy_tables
from project_validator.parsing import ParseError, Span

MISSING_MESSAGE = "PyYAML >= 6.0 is required (python3 -m pip install PyYAML, or the distro's python3-yaml package)"
NESTED_MESSAGE = "nested too deeply to read"


class YamlError(ParseError):
    pass


def _import_yaml() -> ModuleType | None:
    try:
        return importlib.import_module("yaml")
    except ImportError:
        return None


_yaml = _import_yaml()


def available() -> bool:
    return _yaml is not None


@dataclass(frozen=True, slots=True)
class Tagged:
    """A value with a local tag a tool defines (GitLab's `!reference [.setup, script]`, CloudFormation's `!Ref`)."""

    tag: str
    value: object


@cache
def _escape_safe() -> type:
    """The safe loader, where an escape naming no character (`"\\U99999999"`) is a scanner error, not chr()'s
    ValueError (OverflowError before Python 3.13)."""
    yaml: Any = _yaml

    # PyYAML ships no type hints: its loaders are Any.
    class Loader(yaml.SafeLoader):  # type: ignore[misc]
        def scan_flow_scalar_non_spaces(self, double: bool, start_mark: Any) -> list[str]:
            try:
                return list(super().scan_flow_scalar_non_spaces(double, start_mark))
            except (ValueError, OverflowError) as error:
                problem = "found an escape that names no character"
                raise yaml.scanner.ScannerError("while scanning a quoted scalar", start_mark, problem) from error

    return Loader


@cache
def _tabs_white() -> type:
    """`_escape_safe`, where a tab is white space outside indentation as in YAML 1.2; PyYAML accepts only spaces.

    Here: between a plain scalar's words. `_tabs_separate`: between tokens.
    """

    # PyYAML ships no type hints: its loaders are Any.
    class Loader(_escape_safe()):  # type: ignore[misc]
        def white(self) -> int:
            """How many spaces and tabs are next."""
            length = 0
            while self.peek(length) in " \t":
                length += 1
            return length

        def scan_plain_spaces(self, indent: int, start_mark: Any) -> list[str] | None:
            """The white space after a plain scalar's word, a tab kept like a space."""
            white = self.prefix(self.white())
            self.forward(len(white))
            if not white or self.peek() in _LINE_ENDS[1:]:
                # PyYAML ships no type hints: its methods return Any.
                return super().scan_plain_spaces(indent, start_mark)  # type: ignore[no-any-return]
            return [white]

    return Loader


@cache
def _tabs_separate() -> type:
    """`_tabs_white`, where a tab separates tokens (`kind: Service<TAB>`, before a comment, on an empty line), not as
    indentation."""

    # PyYAML ships no type hints: its loaders are Any.
    class Loader(_tabs_white()):  # type: ignore[misc]
        def scan_to_next_token(self) -> None:
            super().scan_to_next_token()
            while self.peek() == "\t" and self.tab_separates():
                self.forward(self.white())
                super().scan_to_next_token()

        def tab_separates(self) -> bool:
            """Whether the white space here separates rather than indents: in a flow collection, after text on the
            line, or before only a comment or the line's end."""
            written = self.buffer[self.pointer - self.column : self.pointer].strip(" \t")
            return bool(self.flow_level or written) or self.peek(self.white()) in _LINE_ENDS + "#"

    return Loader


_LINE_ENDS = "\0\r\n\x85\u2028\u2029"


@cache
def _yaml_1_2() -> type:
    """`_tabs_separate`, where `:` starts a plain scalar in a flow collection (`[:a, :b]`) as in YAML 1.2: when not
    followed by a space or flow indicator."""

    # PyYAML ships no type hints: its loaders are Any.
    class Loader(_tabs_separate()):  # type: ignore[misc]
        def colon_scalar(self) -> bool:
            """Whether the `:` here starts a plain scalar: in a flow collection, at an entry's start (after `[`, `{` or
            `,`, so not `{"a":1}`), followed by a safe character."""
            if not self.flow_level or self.peek() != ":" or self.peek(1) in _NOT_PLAIN_SAFE:
                return False
            at = self.pointer - 1
            while at >= 0 and self.buffer[at] in " \t\r\n":
                at -= 1
            return at >= 0 and self.buffer[at] in "[{,"

        def check_value(self) -> bool:
            return not self.colon_scalar() and bool(super().check_value())

        def check_plain(self) -> bool:
            return self.colon_scalar() or bool(super().check_plain())

    return Loader


_NOT_PLAIN_SAFE = "\0 \t\r\n\x85\u2028\u2029,[]{}"


def _tagged(prefix: str) -> Callable[[Any, str, Any], Tagged]:
    """A constructor keeping a value whose tag is `prefix` and a suffix as `Tagged`."""

    def construct(loader: Any, suffix: str, node: Any) -> Tagged:
        yaml: Any = _yaml
        if isinstance(node, yaml.SequenceNode):
            return Tagged(tag=f"{prefix}{suffix}", value=loader.construct_sequence(node))
        if isinstance(node, yaml.MappingNode):
            return Tagged(tag=f"{prefix}{suffix}", value=loader.construct_mapping(node))
        return Tagged(tag=f"{prefix}{suffix}", value=loader.construct_scalar(node))

    return construct


@cache
def _loader() -> type:
    """A safe loader that keeps values with local tags, or Python ones (`!!python/name:x`, MkDocs Material's emoji
    setting), as `Tagged` instead of rejecting them; nothing is constructed."""
    yaml: Any = _yaml

    # PyYAML ships no type hints: its loaders are Any.
    class Loader(_yaml_1_2()):  # type: ignore[misc]
        def construct_mapping(self, node: Any, deep: bool = False) -> dict[object, object]:
            """A mapping where a tagged collection key (`? !t {a: 1}`) is unhashable like an untagged one.

            A `Tagged` passes the loader's hashable-key check, so hashing its value raises TypeError here.
            """
            try:
                # PyYAML ships no type hints: its methods return Any.
                return super().construct_mapping(node, deep=deep)  # type: ignore[no-any-return]
            except TypeError as error:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping", node.start_mark, "found unhashable key", node.start_mark
                ) from error

    Loader.add_multi_constructor("!", _tagged("!"))
    Loader.add_multi_constructor("tag:yaml.org,2002:python/", _tagged("!!python/"))
    return Loader


def _position(error: Exception) -> tuple[int, int] | tuple[()]:
    """The error's line and column (from 1): the problem's mark, else its context's."""
    mark = getattr(error, "problem_mark", None) or getattr(error, "context_mark", None)
    return () if mark is None else (mark.line + 1, mark.column + 1)


def load(text: str) -> object:
    """The YAML document of `text`; a value with a local tag is a `Tagged`."""
    if _yaml is None:
        raise YamlError(MISSING_MESSAGE)
    try:
        return _yaml.load(text, Loader=_loader())
    except _yaml.YAMLError as error:
        raise YamlError(str(error).replace("\n", " "), *_position(error)) from error
    except RecursionError as error:
        raise YamlError(NESTED_MESSAGE) from error


def loaded(text: str) -> object:
    """`load`, with the `YamlError` returned instead of raised: for a reader that notes the file and goes on."""
    try:
        return load(text)
    except YamlError as error:
        return error


def load_pairs(text: str) -> object:
    """`load`, but a top-level mapping is an ordered list of (key, value) pairs keeping repeated keys (Cirrus CI's
    `task:`)."""
    if _yaml is None:
        raise YamlError(MISSING_MESSAGE)
    loader = _loader()(text)
    try:
        root = loader.get_single_node()
        if not isinstance(root, _yaml.MappingNode):
            return None if root is None else loader.construct_document(root)
        loader.flatten_mapping(root)
        return [
            (loader.construct_object(key, deep=True), loader.construct_object(value, deep=True))
            for key, value in root.value
        ]
    except _yaml.YAMLError as error:
        raise YamlError(str(error).replace("\n", " "), *_position(error)) from error
    except RecursionError as error:
        raise YamlError(NESTED_MESSAGE) from error
    finally:
        loader.dispose()


type Place = tuple[str | int, ...]
# Most depth and places recorded per document.
_DEEPEST_PLACE: int = policy_tables.load("limits")["yaml"]["deepest_place"]
_MOST_PLACES: int = policy_tables.load("limits")["yaml"]["most_places"]


def places(text: str) -> Callable[[Place], Span | None]:
    """The span of each place (`("jobs", "test", "steps", 3, "run")`) in the YAML document of `text`.

    A key spans itself through its value; an item, itself. A merged key (`<<: *defaults`) is placed where written,
    unless the mapping has its own. A missing place, or a document that does not parse, has no span.
    """
    found: dict[Place, Span] = {}
    if _yaml is not None:
        try:
            root = _yaml.compose(text, Loader=_yaml_1_2())
        except (_yaml.YAMLError, RecursionError):
            root = None
        pending: list[tuple[Place, Any]] = [((), root)] if root is not None else []
        while pending and len(found) < _MOST_PLACES:
            place, node = pending.pop()
            for at, start, child in _children(node, place) if len(place) < _DEEPEST_PLACE else ():
                if at not in found:
                    found[at] = Span(
                        start.line + 1, start.column + 1, child.end_mark.line + 1, child.end_mark.column + 1
                    )
                    pending.append((at, child))
    return found.get


def _children(node: Any, place: Place) -> Iterator[tuple[Place, Any, Any]]:
    """Each place under `node` with its start and node; a mapping's own keys before merged ones."""
    yaml: Any = _yaml
    if isinstance(node, yaml.SequenceNode):
        yield from (((*place, index), item.start_mark, item) for index, item in enumerate(node.value))
    elif isinstance(node, yaml.MappingNode):
        for key, value in _pairs(node):
            if isinstance(key, yaml.ScalarNode):
                yield (*place, key.value), key.start_mark, value


def _pairs(node: Any) -> list[tuple[Any, Any]]:
    """A mapping's (key, value) nodes: its own, then those of the mappings it merges in (`<<: *a`, `<<: [*a, *b]`)."""
    yaml: Any = _yaml
    merged = [pair for pair in node.value if isinstance(pair[0], yaml.ScalarNode) and pair[0].value == "<<"]
    sources = [value.value if isinstance(value, yaml.SequenceNode) else [value] for _, value in merged]
    mappings = [source for found in sources for source in found if isinstance(source, yaml.MappingNode)]
    return [
        *(pair for pair in node.value if pair not in merged),
        *(pair for source in mappings for pair in source.value),
    ]


def check_documents(text: str) -> None:
    """Check every document of `text` is well-formed YAML, without constructing values, so any tag is accepted."""
    if _yaml is None:
        raise YamlError(MISSING_MESSAGE)
    try:
        for _ in _yaml.compose_all(text, Loader=_yaml_1_2()):
            pass
    except _yaml.MarkedYAMLError as error:
        raise YamlError(error.problem or error.context or "invalid YAML", *_position(error)) from error
    except _yaml.YAMLError as error:
        raise YamlError(str(error).replace("\n", " ")) from error
    except RecursionError as error:
        raise YamlError(NESTED_MESSAGE) from error


def one_or_many(value: object) -> list[object]:
    """A YAML value written as a list or as one item: a list as it is, nothing for null, else the one item (#859)."""
    return value if isinstance(value, list) else [] if value is None else [value]


def items(value: object) -> list[object]:
    """A YAML value that must be a list: the list, or nothing (#859)."""
    return value if isinstance(value, list) else []


def scalar(value: object) -> str:
    """A YAML scalar as written: `true`, not Python's `True` (#859)."""
    return str(value).lower() if isinstance(value, bool) else str(value)


def turned_off(value: str) -> bool:
    """Whether a setting's text switches it off: empty, `0`, `false`, `no` or `off`, in any case (#859)."""
    return value.strip().lower() in {"", "0", "false", "no", "off"}
