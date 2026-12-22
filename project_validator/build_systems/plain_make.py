"""Plain Make as a C and C++ build system (upstream #470): a hand-written makefile, parsed by `make`, never run.

A makefile builds C or C++ when it sets a flags variable (`CFLAGS`), has a rule from C/C++ sources (`%.o: %.cpp`), or
a recipe runs a compiler; one that only runs other tools is not a C build. Its compiler options, each with its
builds, come from the flags variables (`policy/make.toml`) however set, target-specific assignments
(`usan: CFLAGS = -fsanitize=undefined`), and recipe compiler commands. `$(shell …)` output is unknown and noted.

A test goal (named per `policy/make.toml`'s `[tests]`, or any goal of a makefile among the tests) runs tests only if
its recipe runs a project test script or a program named for tests (`./runtest`).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Iterator

from project_validator import policy_tables
from project_validator.build_systems.make import MAKEFILES, Makefile, make_goals, parse_makefile, read_makefile, values
from project_validator.build_systems.model import C_FAMILY, BuildSystem
from project_validator.c_family.test_scripts import of_tests, script, test_script
from project_validator.core import Context
from project_validator.facts import Command, Fact, Facts, Origin, PartlyRead
from project_validator.facts.arguments import program
from project_validator.facts.build import CompilerOption, disjuncts
from project_validator.facts.conditions import NEVER, Choices, Condition, both, either, only
from project_validator.facts.outputs import BuildOutput, ignored_at_top_level
from project_validator.facts.roles import role
from project_validator.facts.settings import SettingsReader
from project_validator.facts.testing import test_runner, tested
from project_validator.facts.tools import Definition, Run

BUILD_SYSTEM = "Make"
_TABLE = policy_tables.load("make")
# Compiler and linker flag variables, with the languages each is passed for.
FLAG_VARIABLES = {name: frozenset(languages) for name, languages in _TABLE["flags"].items()}
LINK_VARIABLES = frozenset(_TABLE["linking"]["variables"])
# Compilers a recipe may run, with their language.
COMPILERS: dict[str, str] = dict(_TABLE["compilers"])
_GOAL_WORDS = frozenset(_TABLE["tests"]["goal_words"])
_SOURCE = re.compile(r"\.(?:c|cc|cpp|cxx)$")
# A suffix rule that compiles C or C++ (`.c.o:`).
_SUFFIX_RULE = re.compile(r"\.(?:c|cc|cpp|cxx)\.o(?:bj)?")
# What precedes a recipe line's program: make's prefixes and unexpanded references (`$(Q)`).
_PREFIXES = re.compile(r"^(?:[@+\-\s]|\$[({][^)}]*[)}])+")
# An unsettled reference (one level of nesting: `$(shell $(CC) -v)`).
_UNEXPANDED = re.compile(r"\$[({](?:[^(){}]|[({][^(){}]*[)}])*[)}]")
# Compiler options that say what it does, not how it builds.
_NOT_BUILD_OPTIONS = frozenset({"-o", "-c"})


def _program(text: str) -> str:
    """The program a recipe line runs, by its name: `gcc` of `@$(Q)/usr/bin/gcc -c a.c`."""
    words = _PREFIXES.sub("", text).split()
    return program(tuple(words))


def _compiler_lines(makefile: Makefile) -> Iterator[tuple[str, Condition, str]]:
    """Each recipe line that runs a compiler, expanded per build, with the language compiled."""
    for rule in makefile.rules.values():
        for step in rule.recipe:
            for text, when in values(makefile, step.text):
                if (language := COMPILERS.get(_program(text))) is not None and (held := both(step.when, when)):
                    yield text, held, language


def _compiles(target: str, prerequisites: Iterable[str]) -> bool:
    return bool(_SUFFIX_RULE.fullmatch(target)) or any(_SOURCE.search(name) for name in prerequisites)


def builds_c_or_cxx(_path: str, text: str) -> bool:
    """Whether a makefile builds C or C++ (see the module)."""
    makefile = parse_makefile(text)
    if FLAG_VARIABLES.keys() & makefile.variables.keys():
        return True
    rules = makefile.rules.items()
    if any(_compiles(target, (name for name, _ in rule.prerequisites)) for target, rule in rules):
        return True
    return next(_compiler_lines(makefile), None) is not None


MAKE = BuildSystem(name=BUILD_SYSTEM, files=MAKEFILES, recognised=builds_c_or_cxx, deferring=True)

# A hand-written makefile writes objects beside the sources and links libraries and programs; no build/ directory
# (upstream #484).
OBJECT_FILES = BuildOutput(
    name="the object files (*.o)",
    languages=C_FAMILY,
    build_systems=frozenset({BUILD_SYSTEM}),
    globs=ignored_at_top_level(r"\*\.o"),
    paths=("main.o",),
    hint="consider ignoring the object files the makefile writes (*.o)",
    artifacts=("*.o", "*.obj", "*.a", "*.lib", "*.so", "*.so.*", "*.dylib", "*.dll", "*.exe"),
)


def _options(
    origin: Origin, texts: Choices[str], languages: frozenset[str], target: str | None = None, *, linking: bool = False
) -> Iterator[Fact]:
    """The options in `texts`, each with its text's builds; a `$(shell …)` is noted."""
    held: dict[str, Condition] = {}
    for text, when in texts:
        if any(found.startswith(("$(shell", "${shell")) for found in _UNEXPANDED.findall(text)):
            reason = "what a $(shell …) prints is not known; the other options are read"
            yield PartlyRead(origin=origin, subject=f"the compiler options of {origin.path}", reason=reason)
        for word in _UNEXPANDED.sub(" ", text).split():
            if word.startswith("-") and word not in _NOT_BUILD_OPTIONS:
                held[word] = either(held.get(word, NEVER), when)
    compiled = only("languages", sorted(languages))
    for word, when in held.items():
        for applies in disjuncts(both(when, compiled)):
            yield CompilerOption(
                origin=origin, build_system=BUILD_SYSTEM, option=word, applies=applies, target=target, linking=linking
            )


def _variable_options(origin: Origin, name: str, texts: Choices[str], target: str | None = None) -> Iterator[Fact]:
    """The options the flags variable `name` holds when it takes `texts` (for `target`, or every target)."""
    if name in FLAG_VARIABLES:
        yield from _options(origin, texts, FLAG_VARIABLES[name], target)
    elif name in LINK_VARIABLES:
        yield from _options(origin, texts, C_FAMILY, target, linking=True)


def _targeted(origin: Origin, makefile: Makefile) -> Iterator[Fact]:
    """The options targets set for themselves (`usan: CFLAGS = -fsanitize=undefined`), each with its builds."""
    for targets, assignment, when in makefile.targeted:
        texts = [(text, held) for text, other in values(makefile, assignment.value) if (held := both(when, other))]
        for target in targets:
            yield from _variable_options(origin, assignment.name, texts, target)


def _option_facts(path: str, makefile: Makefile) -> Iterator[Fact]:
    origin = Origin(path=path)
    for name in (*FLAG_VARIABLES, *sorted(LINK_VARIABLES)):
        yield from _variable_options(origin, name, values(makefile, f"$({name})"))
    yield from _targeted(origin, makefile)
    for text, when, language in _compiler_lines(makefile):
        yield from _options(origin, [(text, when)], frozenset({language}))


def _partly(makefile: Makefile) -> Iterator[Fact]:
    """What make rejects in the makefile and the files it includes (#855), each noted against its file."""
    for path, error in makefile.errors:
        yield PartlyRead(origin=Origin(path=path, span=error.span), subject=f"the file {path}", reason=error.message)


def _read_make(context: Context) -> Iterator[Fact]:
    project = context.project
    for path in project.files():
        if posixpath.basename(path) not in MAKEFILES or role(path) == "vendored":
            continue
        text = project.read_text(path)
        if builds_c_or_cxx(path, text):  # pragma: no mutate (the path is unused: the callback's signature)
            makefile = read_makefile(context, path)
            yield from dict.fromkeys(_option_facts(path, makefile))
            yield from _partly(makefile)


MAKE_READER = SettingsReader(name=BUILD_SYSTEM, files=MAKEFILES, read_project=_read_make)


def testing_goal(goal: str) -> bool:
    """Whether a goal is named for tests (`test`, `check`, `test-unit`, `regress`)."""
    return not _GOAL_WORDS.isdisjoint(re.split(r"[-_/.]", goal.lower()))


def _children(command: Command, facts: Facts) -> Iterator[Command]:
    """The commands `command` runs in turn (a make command's recipes, and what they run)."""
    chain = (*command.via, command.origin)
    for found in facts.of(Command):
        if found.job == command.job and found.via[: len(chain)] == chain:
            yield found


def _named_for_tests(command: Command) -> bool:
    """Whether the program a command runs is named for tests (`./cJSON_test`, `./runtest`)."""
    path = script(command)
    return path is not None and "test" in posixpath.basename(path).lower()


def _testing(command: Command, facts: Facts) -> list[Command]:
    """The commands of a make command of a test goal (or of any goal, in a directory of tests) that run tests."""
    found = make_goals(command)
    if found is None or not (any(map(testing_goal, found[1])) or of_tests(found[0], directory=True)):
        return []
    return [
        child for child in _children(command, facts) if _named_for_tests(child) or test_script(child, facts) is not None
    ]


def _make_test(command: Command, facts: Facts) -> Run | None:
    return tested() if _testing(command, facts) else None


def _test_goals(facts: Facts) -> Iterator[str]:
    """The makefiles whose test goals CI makes, and that run tests."""
    for command in facts.of(Command):
        yield from (child.origin.path for child in _testing(command, facts))


MAKE_TESTS = test_runner(
    name="make test",
    languages=C_FAMILY,
    how="",
    runs=_make_test,
    tests=Definition(found=_test_goals, describe="test goals of a makefile (make test, make check) that run tests"),
    reads=(BUILD_SYSTEM,),
)


__all__ = ["BUILD_SYSTEM", "MAKE", "MAKE_READER", "MAKE_TESTS", "OBJECT_FILES", "builds_c_or_cxx", "testing_goal"]
