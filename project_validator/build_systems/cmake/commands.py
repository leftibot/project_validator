"""What evaluated CMake commands set, as facts: compiler and linker options, build settings, CTest tests, test
executables, CPM and FetchContent dependencies, and custom targets' commands.

Each option and setting records the targets it reaches (`Collector.scoped`): a directory's (`add_compile_options`,
`CMAKE_<LANG>_FLAGS`, `link_libraries`) reaches the targets defined at or below it after it; a target's PRIVATE ones
that target; PUBLIC and INTERFACE ones also the targets linking it, onward over PUBLIC and INTERFACE links. Aliases
resolve. Only targets a CMakeLists.txt (or a file it includes) defines count: not a function's nothing calls."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from itertools import groupby, takewhile
from pathlib import PurePosixPath
from typing import cast

from project_validator import policy_tables
from project_validator.build_systems.cmake.conditions import CONFIGURATION, LANGUAGE, constant
from project_validator.build_systems.cmake.evaluation import Frame, Scope, first_searched
from project_validator.build_systems.cmake.generator_expressions import generated
from project_validator.build_systems.cmake.syntax import Invocation
from project_validator.build_systems.cmake.values import Item, Value, by_argument, elements, project_path
from project_validator.facts import Fact, Origin, Setting
from project_validator.facts.arguments import program
from project_validator.facts.build import (
    BuildSetting,
    BuildTarget,
    BuildUse,
    CompilerOption,
    disjuncts,
    implied_options,
    platform_only,
)
from project_validator.facts.conditions import ALWAYS, Condition, both
from project_validator.facts.dependencies import Declared
from project_validator.facts.roles import role
from project_validator.facts.scopes import Links
from project_validator.facts.testing import NativeModule, test_bodies
from project_validator.facts.tools import within
from project_validator.tools.toolchains import WARNINGS_AS_ERRORS_BY_COMPILER

BUILD_SYSTEM = "CMake"
# The keywords of `target_*` commands, and the scope each gives the words after it (`target_link_libraries`' old ones
# too); before any, a link passes its interface on like PUBLIC.
_KEYWORDS = {"PRIVATE": "PRIVATE", "PUBLIC": "PUBLIC", "INTERFACE": "INTERFACE"} | {
    "LINK_PRIVATE": "PRIVATE",
    "LINK_PUBLIC": "PUBLIC",
    "LINK_INTERFACE_LIBRARIES": "INTERFACE",
}
_LIBRARY_KEYWORDS = frozenset({"STATIC", "SHARED", "MODULE", "OBJECT", "UNKNOWN", "EXCLUDE_FROM_ALL"})
# Variables holding compiler (or linker) flags, for one language and configuration.
_FLAGS = re.compile(
    r"CMAKE_(?:(?P<language>C|CXX|CUDA|OBJC|OBJCXX|Fortran)|(?P<linker>EXE|SHARED|MODULE)_LINKER)_FLAGS"
    r"(?:_(?P<configuration>DEBUG|RELEASE|RELWITHDEBINFO|MINSIZEREL))?"
)
_PROPERTY_OPTIONS = {"COMPILE_OPTIONS": "compile", "COMPILE_DEFINITIONS": "definition", "LINK_OPTIONS": "link"}
# Legacy properties holding options as one space-separated string.
_PROPERTY_FLAGS = {"COMPILE_FLAGS": "compile", "LINK_FLAGS": "link"}
_TEST_REGISTRATIONS = frozenset(
    {"add_test", "catch_discover_tests", "gtest_discover_tests", "gtest_add_tests", "doctest_discover_tests"}
    | {"boost_discover_tests"}
)
_ADD_TEST_KEYWORDS = frozenset({"CONFIGURATIONS", "WORKING_DIRECTORY", "COMMAND_EXPAND_LISTS"})
_NO_OP = policy_tables.load("placeholders")["tests"]
_DEPENDENCY_MANAGERS = {
    **dict.fromkeys(("cpmaddpackage", "cpmfindpackage", "cpmdeclarepackage"), "CPM"),
    **dict.fromkeys(("fetchcontent_declare", "fetchcontent_makeavailable", "fetchcontent_populate"), "FetchContent"),
}
_CUSTOM_TARGET_KEYWORDS = frozenset(
    {"COMMAND", "DEPENDS", "BYPRODUCTS", "WORKING_DIRECTORY", "COMMENT", "JOB_POOL", "JOB_SERVER_AWARE", "VERBATIM"}
    | {"USES_TERMINAL", "COMMAND_EXPAND_LISTS", "SOURCES"}
)
_EXECUTE_PROCESS_KEYWORDS = frozenset(
    {"COMMAND", "WORKING_DIRECTORY", "TIMEOUT", "RESULT_VARIABLE", "RESULTS_VARIABLE", "OUTPUT_VARIABLE"}
    | {"ERROR_VARIABLE", "INPUT_FILE", "OUTPUT_FILE", "ERROR_FILE", "OUTPUT_QUIET", "ERROR_QUIET", "COMMAND_ECHO"}
    | {"OUTPUT_STRIP_TRAILING_WHITESPACE", "ERROR_STRIP_TRAILING_WHITESPACE", "ENCODING", "ECHO_OUTPUT_VARIABLE"}
    | {"ECHO_ERROR_VARIABLE", "COMMAND_ERROR_IS_FATAL"}
)
# The words of `add_executable` and `target_sources` that name no source.
_SOURCE_KEYWORDS = frozenset(
    {"WIN32", "MACOSX_BUNDLE", "EXCLUDE_FROM_ALL", "INTERFACE", "PUBLIC", "PRIVATE", "FILE_SET", "TYPE", "BASE_DIRS"}
    | {"FILES", "HEADERS", "CXX_MODULES"}
)
# How a command names the file an executable target builds (`$<TARGET_FILE:tests>`).
_TARGET_FILE = re.compile(r"\$<TARGET_FILE:([^<>]+)>")
# A source file named as tests (`test_ban.cpp`, `parser_test.cc`, `ParserTests.cpp`).
_TEST_SOURCE = re.compile(r"(?i:tests?|tests?[_-].*|.*[_-]tests?)|.*[a-z]Tests?")
_CUSTOM_COMMAND_KEYWORDS = _CUSTOM_TARGET_KEYWORDS | {
    "OUTPUT",
    "MAIN_DEPENDENCY",
    "IMPLICIT_DEPENDS",
    "DEPFILE",
    "APPEND",
    "DEPENDS_EXPLICIT_ONLY",
    "CODEGEN",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class CustomTarget:
    """A custom target: its commands (with origins), run after its dependencies in its directory's build directory;
    `all` targets are built by every build."""

    name: str
    all: bool
    commands: tuple[tuple[tuple[str, ...], Origin], ...]
    depends: tuple[str, ...]
    directory: str


@dataclass(slots=True)
class _Target:
    """A target: where and when (in evaluation order) it is defined, its sources, and whether it compiles any; the
    switches each definition of it is under, the top-level folders it is defined from, and the source entries that
    name no file."""

    origin: Origin
    directory: str
    order: int
    compiles: bool
    sources: list[str] = field(default_factory=list)
    requires: list[frozenset[str]] = field(default_factory=list)
    roots: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    # Each source with the condition it is added under.
    added: list[tuple[str, Condition]] = field(default_factory=list)

    def add(self, frame: Frame, words: Iterable[Value]) -> None:
        """More sources, as `words` name them. One whose file name a reference or generator expression holds
        (`${MORE}`) may be any file; `${DIR}/more.cpp` can only be a file called `more.cpp`."""
        words = tuple(words)
        found = [path for path, _test in _sources(frame, words)]
        self.sources.extend(found)
        self.added.extend((path, frame.condition) for path in found)
        named = (text for word in words for text in elements(word.text))
        self.unread.extend(text for text in named if "$" in posixpath.basename(text))


@dataclass(frozen=True, slots=True)
class _Placed:
    """Where an option was set: its directory, its place in evaluation order, and its scope (PRIVATE, PUBLIC or
    INTERFACE) when on a target."""

    directory: str
    order: int
    scope: str = "PRIVATE"
    # A directory's last values reach its own targets only: a subdirectory has those it saw when added (#818).
    here_only: bool = False

    def covers(self, directory: str) -> bool:
        """Whether a target defined in `directory` is where the option applies."""
        return directory == self.directory if self.here_only else within(directory, self.directory)


@dataclass(frozen=True, slots=True)
class _Link:
    """A target (None: every target defined later at or below `directory`) linking `library` in `scope`."""

    target: str | None
    library: str
    scope: str
    directory: str
    order: int


def _really_evaluated(frame: Frame) -> bool:
    """Whether evaluation got here from a CMakeLists.txt or a file it includes: not a function nothing calls, nor a
    file nothing includes (a `cmake -P` script)."""
    # Not an uncalled function or macro, nor one only they call (its stack starts at the uncalled one).
    if not frame.stack or not frame.stack[0].endswith((".txt", ".cmake")):  # pragma: no mutate (unincluded: see below)
        return False
    unread = f"{frame.stack[0]} is included"
    return not all(unread in applies.requires for applies in disjuncts(frame.condition))


def _named(name: str) -> bool:
    """Whether `name` is a target's own name: not empty, unexpanded, a generator expression or imported (`fmt::fmt`)."""
    return bool(name) and not any(part in name for part in ("${", "$<", "::"))


def _definition(text: str) -> str:
    return text if text.startswith(("-D", "/D")) else f"-D{text}"


def _registered_test(words: list[str]) -> tuple[str, ...]:
    """`add_test`'s test name and command words (`NAME n COMMAND c args...` or the old `add_test(n c args...)`)."""
    if words[:1] == ["NAME"]:
        name = words[1] if len(words) > 1 else ""
        command = words[words.index("COMMAND") + 1 :] if "COMMAND" in words else []
        stops = [at for at, word in enumerate(command) if word in _ADD_TEST_KEYWORDS]
        return (name, *command[: stops[0] if stops else len(command)])
    return tuple(words)


def _no_op(command: tuple[str, ...]) -> bool:
    """Whether a test's command cannot fail: `true`, `echo`, `cmake -E echo` (upstream #480)."""
    name = program(command)
    if name == "cmake" and command[1:2] == ("-E",):
        return len(command) > 2 and command[2] in _NO_OP["cmake_modes"]
    return name in policy_tables.load("inert_commands")["programs_that_do_nothing"]


@dataclass(slots=True)
class Collector:
    """An `Observer` that records what each command sets."""

    facts: list[Fact] = field(default_factory=list)
    targets: dict[str, list[CustomTarget]] = field(default_factory=dict)
    dependencies: dict[str, list[str]] = field(default_factory=dict)
    # Variables a path was resolved into (`file(REAL_PATH)`), with the path as written, so guards read the path.
    resolved: dict[str, str] = field(default_factory=dict)
    # The commands `execute_process()` runs (in a `cmake -P` script).
    processes: list[tuple[tuple[str, ...], Origin]] = field(default_factory=list)
    # Executables `add_executable()` defines: origin, and each source with whether it is a test's.
    executables: dict[str, tuple[Origin, list[tuple[str, bool]]]] = field(default_factory=dict)
    # Executables CTest tests run, by file name (`add_test`'s command, a `*_discover_tests` call's target).
    registered: set[str] = field(default_factory=set)
    # Each CTest registration: its fact, and the executables it runs.
    registrations: list[tuple[Setting, tuple[str, ...]]] = field(default_factory=list)
    # For each option's reach (see `scoped`): the commands evaluated so far, the targets defined, aliases, links, and
    # where each option was set.
    order: int = 0
    built: dict[str, _Target] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    links: list[_Link] = field(default_factory=list)
    placed: dict[CompilerOption | BuildSetting, list[_Placed]] = field(default_factory=dict)

    def invoked(self, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
        self.order += 1
        if (handler := _COMMANDS.get(invocation.name)) is not None:
            handler(self, frame, invocation, words)
        elif invocation.name in _TEST_REGISTRATIONS:
            registered = _registered_test([word.text for word in words])
            named = invocation.name == "add_test" and registered[:1] not in ((), ("",))
            # A test that cannot fail registers no test; kept apart so the finding says why.
            placeholder = named and _no_op(registered[1:])
            self.ctest(
                frame, invocation, *(("placeholder", registered) if placeholder else ("registers", invocation.name))
            )
            if named:
                self.ctest(frame, invocation, "test", registered)
            command = registered[1:2] if invocation.name == "add_test" else tuple(word.text for word in words[:1])
            executables = tuple(PurePosixPath(target_of(word)).name for word in command)
            self.registered.update(executables)
            if not placeholder and isinstance(fact := self.facts[-2 if named else -1], Setting):
                self.registrations.append((fact, executables))
        elif invocation.name in _DEPENDENCY_MANAGERS:
            manager = _DEPENDENCY_MANAGERS[invocation.name]
            self.facts.append(Declared(origin=frame.origin(invocation), manager=manager))

    def finished(self, frame: Frame) -> None:
        """The CMake variables a directory has last, its own or as its parents had them when it was added, as
        settings; those that hold flags, as options too, reaching every target of the directory itself."""
        start = len(self.facts)
        for name, items in _visible(frame.scope).items():
            if items is None or not name.startswith("CMAKE_"):
                continue
            for item in items:
                if item.origin is not None:
                    self._variable(frame, name, item, item.origin)
        self._place(start, _Placed(frame.directory, -1, here_only=True))  # pragma: no mutate (orders start at 1)

    def _place(self, start: int, placed: _Placed) -> None:
        """Record where the facts from `start` on were set: the callers add only options and settings."""
        for fact in self.facts[start:]:
            self.placed.setdefault(cast("CompilerOption | BuildSetting", fact), []).append(placed)

    def define(
        self, frame: Frame, invocation: Invocation, name: str, words: Iterable[Value], *, compiles: bool
    ) -> None:
        """A target that `add_library()` or `add_executable()` defines, with the sources `words` name."""
        if _named(name) and _really_evaluated(frame):
            new = _Target(frame.origin(invocation), frame.directory, self.order, compiles)
            target = self.built.setdefault(name, new)
            target.add(frame, words)
            target.requires += (applies.requires for applies in disjuncts(frame.condition))
            target.roots += (item.text for item in frame.scope.get("CMAKE_SOURCE_DIR") or ())

    def scoped(self) -> Iterator[Fact]:
        """The facts, each option and setting with the targets it reaches, and the targets that compile; as they are
        when no target compiles."""
        targets = {name: found for name, found in self.built.items() if found.compiles}
        if not targets:
            yield from self.facts
            return
        links = self._links(targets)
        for fact in self.facts:
            if isinstance(fact, CompilerOption | BuildSetting):  # each is placed where it is added
                reached = (self._reach(fact.target, placed, targets, links) for placed in self.placed[fact])
                yield replace(fact, reaches=frozenset().union(*reached))
            else:
                yield fact
        for name, target in targets.items():
            yield BuildTarget(
                origin=target.origin,
                build_system=BUILD_SYSTEM,
                name=name,
                directory=target.directory,
                sources=tuple(dict.fromkeys(target.sources)),
                requires=tuple(dict.fromkeys(target.requires)),
                unread=tuple(dict.fromkeys(target.unread)),
                roots=tuple(dict.fromkeys(target.roots)),
                platform_sources=platform_only(target.added),
            )

    def _links(self, targets: Mapping[str, _Target]) -> Links:
        """Who links what, aliases resolved; `link_libraries()` links every target defined later at or below."""
        links = Links()
        for link in self.links:
            library = self.aliases.get(link.library, link.library)
            if link.target is not None:
                consumer = self.aliases.get(link.target, link.target)
                links.add(consumer, library, uses=link.scope != "INTERFACE", passes=link.scope != "PRIVATE")
                continue
            for name, target in targets.items():
                if target.order > link.order and within(target.directory, link.directory):
                    links.add(name, library, uses=True, passes=False)
        return links

    def _reach(self, name: str | None, placed: _Placed, targets: Mapping[str, _Target], links: Links) -> frozenset[str]:
        """The compiling targets an option set on target `name` (None: on the directory) reaches."""
        if name is None:
            return frozenset(
                found
                for found, target in targets.items()
                if target.order > placed.order  # pragma: no mutate (one order per command)
                and placed.covers(target.directory)
            )
        name = self.aliases.get(name, name)
        own = {name} if placed.scope != "INTERFACE" and name in targets else set()
        passed = links.consumers(name) if placed.scope != "PRIVATE" else frozenset()
        return frozenset(own | {found for found in passed if found in targets})

    def test_executables(self) -> Iterator[Setting]:
        """Executables built from test sources, as (name, whether every source is a test's); those CTest runs count
        as CTest's tests once CTest is enabled."""
        enabled = any(
            isinstance(fact, Setting) and fact.tool == "CTest" and fact.key == "enables" for fact in self.facts
        )
        for name, (origin, sources) in self.executables.items():
            tests = [test for _path, test in sources]
            if any(tests) and not (enabled and name in self.registered):
                yield Setting(origin=origin, tool="CMake", key="test executable", value=(name, all(tests)))

    def empty_registrations(self, read: Callable[[str], str | None]) -> None:
        """Mark a CTest registration whose executables' tests all have empty bodies as registering none (upstream
        #583)."""
        for fact, executables in self.registrations:
            built = [self.executables.get(name) for name in executables]
            sources = [path for found in built if found is not None for path, _test in found[1]]
            if built and None not in built and (declaring := _only_empty(sources, read)):
                self.facts[self.facts.index(fact)] = replace(fact, key="empty", value=(executables[0], *declaring))

    def _variable(self, frame: Frame, name: str, item: Item, origin: Origin) -> None:
        self.facts += variable_facts(origin, name, item.text, both(frame.condition, item.when))

    def _add(self, origin: Origin, builds: Condition, options: Iterable[str], kind: str, target: str | None) -> None:
        for option in options:
            for applies in disjuncts(builds):
                self.facts.append(
                    CompilerOption(
                        origin=origin,
                        build_system=BUILD_SYSTEM,
                        option=option,
                        linking=kind == "link",
                        applies=applies,
                        target=target,
                    )
                )

    def options(
        self,
        frame: Frame,
        invocation: Invocation,
        words: Iterable[Value],
        kind: str,
        target: str | None = None,
        scope: str = "PRIVATE",
    ) -> None:
        """Options as `add_compile_options()` takes them, each word (or generator expression's list) in its builds;
        on a `target`, in its `scope`."""
        start = len(self.facts)
        for word in words:
            for value in generated(word.text):
                options = [_definition(option) if kind == "definition" else option for option in elements(value.text)]
                builds = both(frame.condition, word.when, value.when)
                self._add(word.origin or frame.origin(invocation), builds, options, kind, target)
        self._place(start, _Placed(frame.directory, self.order, scope))

    def uses(self, frame: Frame, invocation: Invocation, kind: str, names: Iterable[str]) -> None:
        origin = frame.origin(invocation)
        self.facts += (
            BuildUse(origin=origin, build_system=BUILD_SYSTEM, kind=kind, name=name, applies=applies)
            for name in names
            for applies in disjuncts(frame.condition)
        )

    def ctest(self, frame: Frame, invocation: Invocation, key: str, value: object) -> None:
        self.facts.append(Setting(origin=frame.origin(invocation), tool="CTest", key=key, value=value))

    def guard(self, frame: Frame, invocation: Invocation, text: str) -> None:
        self.facts.append(Setting(origin=frame.origin(invocation), tool=BUILD_SYSTEM, key="guard", value=text))

    def setting(
        self,
        frame: Frame,
        invocation: Invocation,
        name: str,
        value: Value,
        target: str | None,
        *,
        default: bool = False,
    ) -> None:
        start = len(self.facts)
        self.facts += warnings_as_errors(
            frame.origin(invocation), name, value.text, both(frame.condition, value.when), target
        )
        for applies in disjuncts(both(frame.condition, value.when)):
            origin = frame.origin(invocation)
            self.facts.append(
                BuildSetting(
                    origin=origin,
                    build_system=BUILD_SYSTEM,
                    name=name,
                    value=value.text,
                    applies=applies,
                    target=target,
                    default=default,
                )
            )
        self._place(start, _Placed(frame.directory, self.order))


def variable_facts(origin: Origin, name: str, value: str, builds: Condition) -> Iterator[Fact]:
    """A CMake variable's value, in `builds`, as a setting; the flags of one that holds flags, as options too."""
    for applies in disjuncts(builds):
        yield BuildSetting(origin=origin, build_system=BUILD_SYSTEM, name=name, value=value, applies=applies)
    yield from warnings_as_errors(origin, name, value, builds)
    if flags := _FLAGS.fullmatch(name):
        kind = "link" if flags["linker"] else "compile"
        for applies in disjuncts(both(builds, _flags_builds(flags))):
            for option in value.split():
                yield CompilerOption(
                    origin=origin, build_system=BUILD_SYSTEM, option=option, applies=applies, linking=kind == "link"
                )


_WARNINGS_AS_ERRORS = frozenset({"CMAKE_COMPILE_WARNING_AS_ERROR", "COMPILE_WARNING_AS_ERROR"})


def warnings_as_errors(
    origin: Origin, name: str, value: str, builds: Condition, target: str | None = None
) -> Iterator[CompilerOption]:
    """`CMAKE_COMPILE_WARNING_AS_ERROR` (or a target's `COMPILE_WARNING_AS_ERROR`) on passes each compiler its flag."""
    if name in _WARNINGS_AS_ERRORS and constant(value):
        yield from implied_options(origin, BUILD_SYSTEM, WARNINGS_AS_ERRORS_BY_COMPILER, builds, target)


def _flags_builds(flags: re.Match[str]) -> Condition:
    language = LANGUAGE.equal_to(flags["language"]) if flags["language"] else ALWAYS
    configuration = CONFIGURATION.equal_to(flags["configuration"]) if flags["configuration"] else ALWAYS
    return both(language, configuration)


def _global_options(kind: str) -> Callable[[Collector, Frame, Invocation, list[Value]], None]:
    def record(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
        collector.options(frame, invocation, words, kind)

    return record


def _target_options(kind: str) -> Callable[[Collector, Frame, Invocation, list[Value]], None]:
    def record(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
        for scope, options in _by_scope(words[1:], "PRIVATE"):
            collector.options(frame, invocation, options, kind, words[0].text, scope)

    return record


def _by_scope(words: Iterable[Value], first: str) -> Iterator[tuple[str, list[Value]]]:
    """`words` grouped by the scope keyword before them (`first` before any); `BEFORE` is dropped."""
    scope = first
    group: list[Value] = []
    for word in words:
        if word.text in _KEYWORDS or word.text == "BEFORE":
            if group:
                yield scope, group
            scope, group = _KEYWORDS.get(word.text, scope), []
        else:
            group.append(word)
    if group:
        yield scope, group


# A variable reference as written (`${CMAKE_THREAD_LIBS_INIT}`), read before evaluation empties an unset one.
_REFERENCE = re.compile(r"\$\{(\w+)\}")


def _linked(
    collector: Collector,
    frame: Frame,
    invocation: Invocation,
    groups: list[tuple[str, list[Value]]],
    target: str | None,
) -> None:
    """Flags among linked libraries (`-fsanitize=address`) are link options; the rest are links, and they and the
    variables written among them are recorded as used."""
    for scope, words in groups:
        flags = (word for word in words if word.text.startswith("-"))
        collector.options(frame, invocation, flags, "link", target, scope)
        libraries = [word.text for word in words if word.text and not word.text.startswith("-")]
        collector.links += (_Link(target, library, scope, frame.directory, collector.order) for library in libraries)
        collector.uses(frame, invocation, "library", libraries)
    written = (name for argument in invocation.arguments for name in _REFERENCE.findall(argument.text))
    collector.uses(frame, invocation, "variable", written)


def _link_libraries(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`target_link_libraries(target ...)`."""
    if words:
        _linked(collector, frame, invocation, list(_by_scope(words[1:], "PUBLIC")), words[0].text)


def _global_link_libraries(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`link_libraries(...)`: linked by every target below."""
    _linked(collector, frame, invocation, [("PRIVATE", words)], None)


def _find_package(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`find_package(Threads REQUIRED)`: the package is used."""
    collector.uses(frame, invocation, "package", (word.text for word in words[:1]))


def _add_definitions(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    flags = (Value(flag, word.when, word.origin) for word in words for flag in word.text.split())
    collector.options(frame, invocation, flags, "compile")


def _property(
    collector: Collector, frame: Frame, invocation: Invocation, target: str | None, name: str, values: list[Value]
) -> None:
    """A property holding options sets them; a target's other properties are settings; other scopes' are ignored."""
    if name in _PROPERTY_OPTIONS:
        collector.options(frame, invocation, values, _PROPERTY_OPTIONS[name], target)
    elif name in _PROPERTY_FLAGS:
        listed = [replace(value, text=";".join(value.text.split())) for value in values]
        collector.options(frame, invocation, listed, _PROPERTY_FLAGS[name], target)
    elif target is not None:
        for when, group in groupby(values, key=lambda value: value.when):
            collector.setting(frame, invocation, name, Value(";".join(value.text for value in group), when), target)


_COMPILE_FEATURE_STANDARD = re.compile(r"(?P<language>c|cxx|cuda)_std_(?P<standard>\w+)")


def _compile_features(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`target_compile_features(app PUBLIC cxx_std_20)`, recorded as the target's `CXX_STANDARD` setting."""
    for word in words[1:]:
        if found := _COMPILE_FEATURE_STANDARD.fullmatch(word.text):
            name = f"{found['language'].upper()}_STANDARD"
            collector.setting(frame, invocation, name, Value(found["standard"], word.when), words[0].text)


def _set_target_properties(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    texts = [word.text for word in words]
    if "PROPERTIES" not in texts:
        return
    split = texts.index("PROPERTIES")
    pairs = by_argument(words[split + 1 :])
    for target in texts[:split]:
        # A last name with no value sets nothing.
        for name, values in zip(pairs[::2], pairs[1::2], strict=False):  # pragma: no mutate (strict's default is False)
            _property(collector, frame, invocation, target, name[0].text, values)


def _set_property(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`set_property(TARGET t... PROPERTY name values...)`, or of a DIRECTORY or GLOBAL, for every target in it."""
    texts = [word.text for word in words]
    if "PROPERTY" not in texts or texts[0] not in ("TARGET", "DIRECTORY", "GLOBAL"):
        return
    split = texts.index("PROPERTY")
    if split + 1 >= len(words):  # pragma: no mutate (a property with no value sets nothing)
        return
    targets = (
        [text for text in texts[1:split] if text not in ("APPEND", "APPEND_STRING")] if texts[0] == "TARGET" else [None]
    )
    for target in targets:
        _property(collector, frame, invocation, target, texts[split + 1], words[split + 2 :])


def _option(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """An option's default (`option`, `cmake_dependent_option`); a dependent option's condition is a guard."""
    arguments = by_argument(words)
    if len(arguments) >= 2:
        for value in arguments[2] if len(arguments) > 2 else [Value("OFF")]:
            collector.setting(frame, invocation, words[0].text, value, None, default=True)
    if invocation.name == "cmake_dependent_option" and len(arguments) >= 4:
        collector.guard(frame, invocation, arguments[3][0].text)


def _guard(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """What an `if()` or `elseif()` tests, as written, to say what the project guards on (`PROJECT_IS_TOP_LEVEL`). A
    variable a path was resolved into reads as the path."""
    texts = (collector.resolved.get(word.text.removeprefix("${").removesuffix("}"), word.text) for word in words)
    collector.guard(frame, invocation, " ".join(texts))


def _resolve(collector: Collector, _frame: Frame, invocation: Invocation, _words: list[Value]) -> None:
    """`file(REAL_PATH path var)`, `get_filename_component(var path REALPATH|ABSOLUTE)`: `var` holds the unexpanded
    path."""
    raw = [argument.text for argument in invocation.arguments]
    if invocation.name == "file" and raw[:1] == ["REAL_PATH"] and len(raw) >= 3:
        collector.resolved[raw[2]] = raw[1]
    elif invocation.name == "get_filename_component" and len(raw) >= 3 and raw[2] in ("REALPATH", "ABSOLUTE"):
        collector.resolved[raw[0]] = raw[1]


def _string(collector: Collector, frame: Frame, invocation: Invocation, _words: list[Value]) -> None:
    """`string(COMPARE EQUAL a b var)` tests what `if(a STREQUAL b)` would, so it is a guard."""
    raw = [argument.text for argument in invocation.arguments]
    if raw[:2] == ["COMPARE", "EQUAL"] and len(raw) >= 5:
        collector.guard(frame, invocation, f"{raw[2]} STREQUAL {raw[3]}")


def _set(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """A cache variable's default: `set(NAME value CACHE type "help")`."""
    texts = [word.text for word in words]
    if "CACHE" in texts and texts.index("CACHE") >= 1:
        value = ";".join(texts[1 : texts.index("CACHE")])
        collector.setting(frame, invocation, texts[0], Value(value, words[0].when), None, default=True)


def _find_program(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`find_program(VAR name...)`: the variable holds the first name searched for, in the builds it runs in (CTest's
    `MEMORYCHECK_COMMAND` found as valgrind runs the tests under it)."""
    if (found := first_searched([word.text for word in words])) is not None:
        collector.setting(frame, invocation, words[0].text, Value(found, words[0].when), None)


def _enable_testing(collector: Collector, frame: Frame, invocation: Invocation, _words: list[Value]) -> None:
    collector.ctest(frame, invocation, "enables", True)


def _include(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    if not words:
        return
    if words[0].text == "CTest":
        _enable_testing(collector, frame, invocation, words)
    elif words[0].text.endswith("CPM.cmake"):
        collector.facts.append(Declared(origin=frame.origin(invocation), manager="CPM"))


def _commands(
    words: Iterable[Value], origin: Origin, keywords: frozenset[str] = _CUSTOM_TARGET_KEYWORDS
) -> Iterator[tuple[tuple[str, ...], Origin]]:
    """A custom target's commands: the words after its name (and ALL), then after each COMMAND; first values only."""
    current: list[str] | None = []
    for word in (word for word in words if word.choice == 0):
        if word.text in keywords:
            if current:
                yield tuple(current), origin
            current = [] if word.text == "COMMAND" else None
        elif current is not None:
            current.append(word.text)
    if current:
        yield tuple(current), origin


def _add_custom_target(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    if not words:
        return
    texts = [word.text for word in words]
    built_by_all = texts[1:2] == ["ALL"]
    rest = words[2 if built_by_all else 1 :]
    target = CustomTarget(
        name=texts[0],
        all=built_by_all,
        commands=tuple(_commands(rest, frame.origin(invocation))),
        depends=_following(texts[1:], "DEPENDS", _CUSTOM_TARGET_KEYWORDS),  # up to the next keyword (#847)
        directory=frame.directory,
    )
    collector.targets.setdefault(target.name, []).append(target)


def _add_custom_command(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`add_custom_command(OUTPUT files... COMMAND ...)`: each output is a custom target that runs the commands."""
    texts = [word.text for word in words]
    if texts[:1] != ["OUTPUT"]:
        return
    ends = [at for at, text in enumerate(texts[1:], 1) if text in _CUSTOM_COMMAND_KEYWORDS] or [len(texts)]
    depends = _following(texts, "DEPENDS")
    commands = tuple(_commands(words[ends[0] :], frame.origin(invocation), _CUSTOM_COMMAND_KEYWORDS))
    for output in texts[1 : ends[0]]:
        target = CustomTarget(name=output, all=False, commands=commands, depends=depends, directory=frame.directory)
        collector.targets.setdefault(output, []).append(target)


def _visible(scope: Scope) -> dict[str, tuple[Item, ...] | None]:
    """Each variable `scope` sees: its own, else its nearest parent's."""
    visible: dict[str, tuple[Item, ...] | None] = {}
    found: Scope | None = scope
    while found is not None:
        for name, items in found.variables.items():
            visible.setdefault(name, items)
        found = found.parent
    return visible


def _following(texts: list[str], keyword: str, keywords: frozenset[str] = _CUSTOM_COMMAND_KEYWORDS) -> tuple[str, ...]:
    """The words after `keyword`, up to the next of the command's `keywords` (`add_custom_command`'s by default)."""
    rest = texts[texts.index(keyword) + 1 :] if keyword in texts else []
    return tuple(takewhile(lambda text: text not in keywords, rest))


def target_of(program: str) -> str:
    """The executable target a program names: `$<TARGET_FILE:name>`, or the bare target name."""
    found = _TARGET_FILE.fullmatch(program)
    return found[1] if found is not None else program


def _sources(frame: Frame, words: Iterable[Value]) -> Iterator[tuple[str, bool]]:
    """Each source in `words`, with whether it is a test's (in a test directory or named so); generator expressions
    are skipped."""
    for word in words:
        for text in elements(word.text):
            if text in _SOURCE_KEYWORDS or text.startswith("$<"):
                continue
            path = project_path(frame.directory, text)
            yield path, role(path) == "test" or bool(_TEST_SOURCE.fullmatch(PurePosixPath(text).stem))


def _only_empty(sources: Iterable[str], read: Callable[[str], str | None]) -> tuple[str, ...]:
    """The `sources` declaring tests, when all their tests are empty; () if any test has a body, none declares a
    test, or a source can't be read."""
    declaring: list[str] = []
    for path in sources:
        bodies = _bodies(path, read(path))
        if bodies is None or not all(bodies):
            return ()
        declaring += [path] if bodies else []
    return tuple(declaring)


def _bodies(path: str, text: str | None) -> list[bool] | None:
    """Whether each test in the C or C++ source has an empty body; None when unreadable."""
    if text is None:
        return None
    return test_bodies("C" if path.endswith(".c") else "C++", text)


def _add_executable(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`add_executable(name [WIN32] sources...)`; an imported executable or an alias builds nothing."""
    if not words or _not_built(collector, words):
        return
    _origin, sources = collector.executables.setdefault(words[0].text, (frame.origin(invocation), []))
    found = list(_sources(frame, words[1:]))
    sources += found
    collector.define(frame, invocation, words[0].text, words[1:], compiles=True)


def _not_built(collector: Collector, words: list[Value]) -> bool:
    """Whether `add_library()` or `add_executable()` defines an alias (recorded) or imported target."""
    texts = [word.text for word in words[1:3]]
    if texts[:1] == ["ALIAS"] and len(words) > 2:
        collector.aliases[words[0].text] = words[2].text
    return bool({"IMPORTED", "ALIAS"} & set(texts))


def _add_library(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`add_library(name [STATIC|SHARED|OBJECT|...] sources...)`; an INTERFACE library compiles nothing."""
    if not words or _not_built(collector, words):
        return
    rest = [word for word in words[1:] if word.text not in _LIBRARY_KEYWORDS]
    interface = [word.text for word in words[1:2]] == ["INTERFACE"]
    collector.define(frame, invocation, words[0].text, rest, compiles=not interface)


def _target_sources(collector: Collector, frame: Frame, _invocation: Invocation, words: list[Value]) -> None:
    """`target_sources(name PRIVATE sources...)`: more sources of a target."""
    if not words:
        return
    named, *listed = words
    if named.text in collector.executables:
        collector.executables[named.text][1].extend(_sources(frame, listed))
    if (target := collector.built.get(named.text)) is not None:
        target.add(frame, listed)


def _python_module(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    """`pybind11_add_module(name ...)` or `nanobind_add_module`: a C++ module for Python; a name with an unknown
    variable is not read."""
    name = words[0].text if words else ""
    module = name if name and "${" not in name else None
    collector.facts.append(NativeModule(origin=frame.origin(invocation), language="C++", host="Python", module=module))
    collector.define(frame, invocation, name, (word for word in words[1:] if not word.text.isupper()), compiles=True)


def _execute_process(collector: Collector, frame: Frame, invocation: Invocation, words: list[Value]) -> None:
    collector.processes += _commands(words, frame.origin(invocation), _EXECUTE_PROCESS_KEYWORDS)


def _add_dependencies(collector: Collector, _frame: Frame, _invocation: Invocation, words: list[Value]) -> None:
    if words:
        collector.dependencies.setdefault(words[0].text, []).extend(word.text for word in words[1:])


_COMMANDS: Mapping[str, Callable[[Collector, Frame, Invocation, list[Value]], None]] = {
    "add_compile_options": _global_options("compile"),
    "add_compile_definitions": _global_options("definition"),
    "add_link_options": _global_options("link"),
    "add_definitions": _add_definitions,
    "target_compile_options": _target_options("compile"),
    "target_compile_definitions": _target_options("definition"),
    "target_link_options": _target_options("link"),
    "target_link_libraries": _link_libraries,
    "link_libraries": _global_link_libraries,
    "find_package": _find_package,
    "target_compile_features": _compile_features,
    "set_target_properties": _set_target_properties,
    "set_property": _set_property,
    "option": _option,
    "cmake_dependent_option": _option,
    "if": _guard,
    "elseif": _guard,
    "set": _set,
    "find_program": _find_program,
    "string": _string,
    "file": _resolve,
    "get_filename_component": _resolve,
    "enable_testing": _enable_testing,
    "include": _include,
    "add_custom_target": _add_custom_target,
    "add_custom_command": _add_custom_command,
    "execute_process": _execute_process,
    "add_dependencies": _add_dependencies,
    "add_executable": _add_executable,
    "add_library": _add_library,
    "target_sources": _target_sources,
    "pybind11_add_module": _python_module,
    "nanobind_add_module": _python_module,
}


__all__ = ["BUILD_SYSTEM", "Collector", "CustomTarget", "target_of", "variable_facts"]
