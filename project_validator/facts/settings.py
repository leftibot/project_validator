"""Setting facts: what the project's configuration files set, per tool.

A `SettingsReader` reads a tool's default files (by name, anywhere) and files a CI command names
(`--rcfile=ci/coverage.ini`). Others query `Facts.settings`, never the files. An unparsable file is unknown.
"""

from __future__ import annotations

import configparser
import re
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase

from project_validator import policy_tables, yaml_support
from project_validator.components import known
from project_validator.core import Context, Project
from project_validator.facts import Command, ConfigurationFile, Fact, Facts, Origin, Setting, Unknown
from project_validator.facts.manifests import load_json, load_toml, nested
from project_validator.facts.roles import fixture_data, role
from project_validator.parsing import ParseError

type Read = Callable[[str, str], Iterable[Fact]]


def _nothing(_path: str, _text: str) -> Iterator[Fact]:
    return iter(())


@dataclass(frozen=True, slots=True, kw_only=True)
class SettingsReader:
    """Reads one tool's settings from its configuration files.

    `files` are names, globs or path ends (`sorbet/config`) found anywhere; `named_by` gives files a command names, and
    `given_by` the settings a command line gives itself (`clang-tidy --config=…`).
    Files only understood together (CMake) are read by `read_project`, once, when one exists, or always if `files` is
    empty.
    """

    name: str
    files: tuple[str, ...]
    read: Read = _nothing
    named_by: Callable[[Command], Iterable[str]] | None = None
    given_by: Callable[[Command], Iterable[Fact]] | None = None
    read_project: Callable[[Context], Iterable[Fact]] | None = None
    # Reads vendored projects' files instead of this project's (their license files).
    vendored: bool = False


def file_reader(name: str, files: tuple[str, ...]) -> SettingsReader:
    """A reader of files whose presence is what counts (`.clang-format`): each is a `ConfigurationFile`, contents
    unread."""
    return SettingsReader(name=name, files=files, read=_nothing)


def known_settings_readers() -> tuple[SettingsReader, ...]:
    """Every settings reader defined by the build systems, shared tools or profiles."""
    return known(SettingsReader)


_GLOB_CHARACTERS = frozenset("*?[")


class _Index:
    """Which readers read a file: plain names are looked up, globs match the name, and patterns with a directory
    match the path's end. Readers keep registration order."""

    def __init__(self, readers: Iterable[SettingsReader]) -> None:
        self.readers = tuple(readers)
        self.names: dict[str, list[SettingsReader]] = {}
        self.globs: list[tuple[str, SettingsReader]] = []
        self.ends: list[tuple[str, SettingsReader]] = []
        for reader in self.readers:
            for pattern in reader.files:
                if "/" in pattern:
                    self.ends.append((pattern, reader))
                elif _GLOB_CHARACTERS & set(pattern):
                    self.globs.append((pattern, reader))
                else:
                    self.names.setdefault(pattern, []).append(reader)

    def reading(self, path: str) -> list[SettingsReader]:
        """The readers that read `path`, each once, in registration order."""
        name = path.rsplit("/", 1)[-1]
        found = {
            id(reader): reader
            for reader in (
                *self.names.get(name, ()),
                *(reader for pattern, reader in self.globs if fnmatchcase(name, pattern)),
                *(
                    reader
                    for pattern, reader in self.ends
                    if fnmatchcase(path, pattern) or fnmatchcase(path, f"*/{pattern}")
                ),
            )
        }
        return [reader for reader in self.readers if id(reader) in found] if len(found) > 1 else list(found.values())


# Hidden directories read at any depth (policy/hidden_directories.toml `read_at_any_depth`, #968).
_ANY_DEPTH = frozenset(policy_tables.load("hidden_directories")["read_at_any_depth"])


def _hidden_directories(readers: Iterable[SettingsReader]) -> frozenset[str]:
    """Hidden directories readers name files in (`.cargo/config.toml`), so they are read too: at the root, or at any
    depth for those their tool reads there (`**/.cargo`)."""
    named = {
        pattern.partition("/")[0]
        for reader in readers
        for pattern in reader.files
        if pattern.startswith(".") and "/" in pattern
    }
    return frozenset(f"**/{name}" if name in _ANY_DEPTH else name for name in named)


def _read_by_default(project: Project, readers: tuple[SettingsReader, ...]) -> Iterator[tuple[SettingsReader, str]]:
    """Each reader with each default file it reads: outside vendored code, or only inside it for a vendored
    reader."""
    index = _Index(readers)
    hidden = _hidden_directories(readers)
    for path in project.files(hidden=hidden):
        vendored = role(path) == "vendored"
        yield from ((reader, path) for reader in index.reading(path) if reader.vendored == vendored)
    for path in project.vendored_files(hidden=hidden):
        yield from ((reader, path) for reader in index.reading(path) if reader.vendored)


def _named(
    project: Project, readers: tuple[SettingsReader, ...], commands: Facts
) -> Iterator[tuple[SettingsReader, str]]:
    """Each reader with each existing file a command names as its configuration."""
    for command in commands.of(Command):
        for reader in readers:
            paths = reader.named_by(command) if reader.named_by else ()
            yield from ((reader, path) for path in paths if project.exists(path))


def settings_facts(context: Context, readers: Iterable[SettingsReader], commands: Facts) -> Iterator[Fact]:
    """The settings in each reader's default files, then in the files `commands` name."""
    project, readers = context.project, tuple(readers)
    wanted = [*_read_by_default(project, readers), *_named(project, readers, commands)]
    for reader, path in dict.fromkeys(wanted):
        yield ConfigurationFile(origin=Origin(path=path), reader=reader.name)
        found = reader.read(path, project.read_text(path))
        # Test data may not parse on purpose: it hides none of the project's settings. A real configuration under
        # tests/ does (#841).
        yield from (fact for fact in found if not isinstance(fact, Unknown)) if fixture_data(path) else found
    for reader in readers:
        if reader.given_by is not None:
            yield from (fact for command in commands.of(Command) for fact in reader.given_by(command))
    # Project readers run once if one of their files exists, or always if they name none.
    project_readers = (*(reader for reader, _ in wanted), *(reader for reader in readers if not reader.files))
    for reader in dict.fromkeys(project_readers):
        if reader.read_project is not None:
            yield from reader.read_project(context)


def plain(value: object) -> object:
    """A setting value as facts hold it: lists become tuples, tables are flattened by `flattened`."""
    if isinstance(value, list):
        return tuple(plain(item) for item in value)
    return value


def flattened(table: Mapping[str, object], prefix: str = "") -> Iterator[tuple[str, object]]:
    """(dotted key, value) for each value in nested tables."""
    for key, value in table.items():
        if isinstance(value, Mapping):
            yield from flattened(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", plain(value)


def settings(
    tool: str, path: str, found: Iterable[tuple[str, object]], *, heuristic: bool = False
) -> Iterator[Setting]:
    for key, value in found:
        origin = Origin(path=path, at=tuple(key.split(".")))
        yield Setting(origin=origin, tool=tool, key=key, value=value, heuristic=heuristic)


def unreadable(tool: str, path: str, error: Exception) -> Unknown:
    return Unknown(
        origin=Origin(path=path, span=error.span if isinstance(error, ParseError) else None),
        subject=f"the {tool} settings",
        reason=f"{error}",
        hides="settings",
        tools=(tool,),
    )


def _document_settings(
    tool: str, path: str, parse: Callable[[], object], errors: type[Exception], keys: tuple[str, ...]
) -> Iterator[Fact]:
    """The flattened settings in the mapping at `keys` of the parsed document; unknown on one of `errors`."""
    try:
        value = parse()
    except errors as error:
        yield unreadable(tool, path, error)
        return
    value = nested(value, *keys)
    if isinstance(value, Mapping):
        yield from settings(tool, path, flattened(value))


def toml_settings(tool: str, path: str, text: str, *table: str) -> Iterator[Fact]:
    """The flattened settings in TOML `table` (`tool`, `coverage`)."""
    return _document_settings(tool, path, lambda: load_toml(text), ValueError, table)


def ini_settings(tool: str, path: str, text: str, sections: Callable[[str], str | None]) -> Iterator[Fact]:
    """The settings in INI sections that `sections` maps to a key prefix (None skips a section)."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error as error:
        yield unreadable(tool, path, error)
        return
    for section in parser.sections():
        if (prefix := sections(section)) is not None:
            yield from settings(tool, path, ((f"{prefix}{key}", value) for key, value in parser.items(section)))


def json_settings(tool: str, path: str, text: str, *keys: str, comments: bool = False) -> Iterator[Fact]:
    """The flattened settings in the JSON object at `keys`."""
    return _document_settings(tool, path, lambda: load_json(text, comments=comments), ValueError, keys)


def yaml_settings(tool: str, path: str, text: str, *keys: str) -> Iterator[Fact]:
    """The flattened settings in the YAML mapping at `keys`, each with its span."""
    places = yaml_support.places(text)
    for fact in _document_settings(tool, path, lambda: yaml_support.load(text), yaml_support.YamlError, keys):
        span = places((*keys, *fact.origin.at)) if isinstance(fact, Setting) else None
        yield fact if span is None else replace(fact, origin=replace(fact.origin, span=span))


def key_value_settings(tool: str, path: str, text: str) -> Iterator[Setting]:
    """The `key = value` lines of a simple configuration file (gcovr.cfg); `#` starts a comment."""
    for line in text.splitlines():
        key, equals, value = line.partition("=")
        if equals and not key.lstrip().startswith("#"):
            yield from settings(tool, path, ((key.strip(), value.strip()),))


def xml_root(tool: str, path: str, text: str) -> ElementTree.Element | Unknown:
    """The root element of an XML file, without namespaces; unknown when it does not parse."""
    try:
        return xml_element(text)
    except ElementTree.ParseError as error:
        return unreadable(tool, path, error)


def xml_element(text: str) -> ElementTree.Element:
    """The root element of an XML document, without namespaces; raises `ParseError` when it does not parse."""
    root = ElementTree.fromstring(text)  # noqa: S314 - the project's own files, parsed without fetching anything
    for element in root.iter():
        element.tag = element.tag.rpartition("}")[2]
    return root


def matched_settings(
    tool: str, path: str, text: str, found: Mapping[str, tuple[re.Pattern[str], object]]
) -> Iterator[Setting]:
    """Settings matched in code (key -> (pattern, value)); a None value takes the first group."""
    for key, (regex, value) in found.items():
        for match in regex.finditer(text):
            yield from settings(tool, path, ((key, match[1] if value is None else value),), heuristic=True)


def parsed_reader[T](
    *, name: str, files: tuple[str, ...], parse: Callable[[str], T], facts: Callable[[str, T], Iterable[Fact]]
) -> SettingsReader:
    """A reader that `parse`s each file's text and gives its `facts`; nothing from a file that does not parse (TOML
    and JSON errors are ValueErrors; its own tool reports them; #862)."""

    def read(path: str, text: str) -> Iterator[Fact]:
        try:
            parsed = parse(text)
        except ValueError:
            return
        yield from facts(path, parsed)

    return SettingsReader(name=name, files=files, read=read)


# How INI and TOML files spell a boolean that is on (configparser's `getboolean`, which mypy and coverage.py use).
_ON = frozenset({"true", "1", "yes", "on"})


def switched_on(setting: Setting | None, *values: str) -> bool:
    """Whether `setting` is on: a TOML boolean, or a word INI files take for true, or one of `values` when given
    (`strict`, `all`); False when it is absent (#913)."""
    if setting is None:
        return False
    if isinstance(setting.value, bool):
        return setting.value
    return str(setting.value).strip().lower() in (values or _ON)


__all__ = [
    "SettingsReader",
    "file_reader",
    "flattened",
    "ini_settings",
    "json_settings",
    "key_value_settings",
    "known_settings_readers",
    "matched_settings",
    "parsed_reader",
    "plain",
    "settings",
    "settings_facts",
    "switched_on",
    "toml_settings",
    "unreadable",
    "xml_element",
    "xml_root",
    "yaml_settings",
]
