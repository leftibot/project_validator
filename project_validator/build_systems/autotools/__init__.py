"""Autotools, read without running it: `configure.ac` is evaluated (`configure`), and each `Makefile.am` read with the
configure.ac above it (`automake`).

The facts are the compiler options in `CFLAGS`/`CXXFLAGS`/`CPPFLAGS` and in `AM_CFLAGS` or per-target flags
(`jq_CFLAGS`), each with its builds, and the tests `make check` (or `distcheck`) runs.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator

from project_validator import policy_tables
from project_validator.build_systems.autotools import automake
from project_validator.build_systems.autotools.configure import Configure, evaluate
from project_validator.build_systems.cmake.values import Item
from project_validator.build_systems.make import make_goals
from project_validator.build_systems.model import C_FAMILY, BuildSystem
from project_validator.core import Context
from project_validator.facts import Command, Fact, Facts, Origin, PartlyRead, Setting
from project_validator.facts.build import CompilerOption, disjuncts
from project_validator.facts.conditions import both, only
from project_validator.facts.paths import directory_of
from project_validator.facts.roles import role
from project_validator.facts.settings import SettingsReader
from project_validator.facts.testing import test_runner, tested
from project_validator.facts.tools import Definition, Run

BUILD_SYSTEM = "Autotools"
CONFIGURE_FILES = ("configure.ac", "configure.in")
MAKEFILE_AM = "Makefile.am"
AUTOTOOLS_FILES = (*CONFIGURE_FILES, MAKEFILE_AM)
# Automake targets that run the Makefile.am's tests.
TEST_TARGETS = frozenset(policy_tables.load("automake")["targets"]["tests"])
# Flag variables configure.ac leaves for the makefiles, and their languages.
_CONFIGURED_FLAGS = {"CFLAGS": frozenset({"C"}), "CXXFLAGS": frozenset({"C++"}), "CPPFLAGS": frozenset({"C", "C++"})}


# Recognised by Makefile.am, not configure.ac, which also configures non-C builds (OCaml, a hand-written Makefile.in).
AUTOTOOLS = BuildSystem(name=BUILD_SYSTEM, files=(MAKEFILE_AM,))


def _options(items: list[Item] | tuple[Item, ...], languages: frozenset[str], target: str | None) -> Iterator[Fact]:
    """The compiler options among `items`, unexpanded references left out."""
    compiled = only("languages", sorted(languages))
    for item in items:
        if item.text.startswith("-") and item.origin is not None:
            for applies in disjuncts(both(item.when, compiled)):
                yield CompilerOption(
                    origin=item.origin, build_system=BUILD_SYSTEM, option=item.text, applies=applies, target=target
                )


def _partly(path: str, configure: Configure | automake.Automake) -> Iterator[Fact]:
    for problem in dict.fromkeys(configure.problems):
        yield PartlyRead(origin=Origin(path=path, span=problem.span), subject=f"the file {path}", reason=problem.reason)


def _configure_facts(path: str, found: Configure) -> Iterator[Fact]:
    for name, languages in _CONFIGURED_FLAGS.items():
        yield from _options(found.variables.get(name) or (), languages, None)
    yield from _partly(path, found)


def _makefile_facts(found: automake.Automake) -> Iterator[Fact]:
    for name, (target, languages) in automake.flag_variables(found).items():
        yield from _options(found.values(name), languages, target)
    if tests := found.tests():
        yield Setting(origin=Origin(path=found.path), tool="Automake", key="tests", value=tests)
    yield from _partly(found.path, found)


def _configure_of(path: str, configured: dict[str, Configure]) -> Configure:
    """The evaluation of the nearest configure.ac above `path` (empty if none)."""
    directory = posixpath.dirname(path)
    while True:
        for name in CONFIGURE_FILES:
            if (found := configured.get(posixpath.join(directory, name))) is not None:
                return found
        if not directory:
            return Configure(path="")
        directory = posixpath.dirname(directory)


def _read_autotools(context: Context) -> Iterator[Fact]:
    project = context.project
    paths = [
        path for path in project.files() if posixpath.basename(path) in AUTOTOOLS_FILES and role(path) != "vendored"
    ]
    configured = {
        path: evaluate(path, project.read_text(path)) for path in paths if posixpath.basename(path) in CONFIGURE_FILES
    }
    for path, found in configured.items():
        yield from _configure_facts(path, found)
    makefiles = [path for path in paths if posixpath.basename(path) == MAKEFILE_AM]
    for path in makefiles:
        yield from dict.fromkeys(
            _makefile_facts(automake.read(path, project.read_text(path), _configure_of(path, configured)))
        )


AUTOTOOLS_READER = SettingsReader(name=BUILD_SYSTEM, files=AUTOTOOLS_FILES, read_project=_read_autotools)


def _make_check(command: Command, facts: Facts) -> Run | None:
    """`make check` (or `distcheck`) where a Makefile.am is, or in a build tree of a project whose top has one."""
    from project_validator.facts.structure import BuildFile, SourceFile  # structure reads the profiles, which use it

    found = make_goals(command)
    if found is None or not TEST_TARGETS & set(found[1]):
        return None
    directory, build_files = found[0], facts.of(BuildFile)
    automake_directories = {
        directory_of(build.origin.path)
        for build in build_files
        if build.build_system == BUILD_SYSTEM  # its build files are the Makefile.am ones (`AUTOTOOLS`)
    }
    files = (found.origin.path for found in (*build_files, *facts.of(SourceFile)))
    in_tree = any(path.startswith(f"{directory}/") for path in files)
    # A build tree outside the sources, of a project whose top has a Makefile.am.
    if directory in automake_directories or ("." in automake_directories and not in_tree):
        return tested()
    return None


def _defined(facts: Facts) -> Iterator[str]:
    """The Makefile.am files that name tests for `make check` to run."""
    yield from (found.path for found in facts.where(Setting, tool="Automake", key="tests"))


MAKE_CHECK = test_runner(
    name="make check",
    languages=C_FAMILY,
    how="make check",
    runs=_make_check,
    tests=Definition(
        found=_defined,
        default=False,
        describe="tests Automake's make check runs (TESTS or check_PROGRAMS in Makefile.am)",
    ),
    reads=(BUILD_SYSTEM,),
)


__all__ = ["AUTOTOOLS", "AUTOTOOLS_FILES", "AUTOTOOLS_READER", "BUILD_SYSTEM", "MAKE_CHECK", "TEST_TARGETS"]
