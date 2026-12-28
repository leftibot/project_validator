"""C and C++ tests that CI runs as the project's own scripts or programs (upstream #482), such as tmux's `regress/*.sh`.

A command runs a test script when its program, or the script its interpreter runs (`sh -x a.sh`), is a test file:
under a directory the project map marks as tests, or one `policy/make.toml` lists. Runs from a makefile recipe are
left to the make command (`project_validator.build_systems.plain_make`).
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.build_systems.make import MAKEFILES
from project_validator.build_systems.model import C_FAMILY
from project_validator.facts import Command, Facts
from project_validator.facts.expansion import joined
from project_validator.facts.paths import directory_of
from project_validator.facts.roles import role
from project_validator.facts.testing import test_runner, tested
from project_validator.facts.tools import Definition, Run, owner

_TESTS = policy_tables.load("make")["tests"]
# Script interpreters, and test directories the project map does not mark as tests.
INTERPRETERS = frozenset(_TESTS["interpreters"])
TEST_DIRECTORIES = frozenset(_TESTS["directories"])
# Each program's options that take a value (`bash -o pipefail`): policy/inert_commands.toml's `valued_options`.
_VALUED: dict[str, frozenset[str]] = {
    name: frozenset(options) for name, options in policy_tables.load("inert_commands")["valued_options"].items()
}
# Interpreter options after which no script follows: a module (`python3 -m pytest`) or a command string.
_NO_SCRIPT = frozenset({"-m", "-c", "-e"})


def of_tests(path: str, *, directory: bool = False) -> bool:
    """Whether `path` is a test: the project map says so, or a parent directory is in `TEST_DIRECTORIES`."""
    parts = PurePosixPath(path).parts if directory else PurePosixPath(path).parts[:-1]
    return role(path, directory=directory) == "test" or any(part.lower() in TEST_DIRECTORIES for part in parts)


def script(command: Command) -> str | None:
    """The project file a command runs: its program given by path (`./tests/run`) or its interpreter's script
    (`sh a.sh`); None for a program on the PATH or an interpreter without a script."""
    words = command.words
    if not words:
        return None
    program = words[0]
    if posixpath.basename(program) not in INTERPRETERS:
        # cmd.exe runs a batch file from the current folder by its bare name (`build.cmd`; #773).
        local = "/" in program or program.lower().endswith((".cmd", ".bat"))
        return joined(command.directory, program) if local else None
    valued = _VALUED.get(posixpath.basename(program), frozenset())
    takes_value = False  # pragma: no mutate (only whether it is true counts)
    for word in words[1:]:
        if word in _NO_SCRIPT:
            return None
        if takes_value:
            takes_value = False  # pragma: no mutate (only whether it is true counts)
        elif word.startswith("-"):
            takes_value = _wants_value(word, valued)
        else:
            return joined(command.directory, word)
    return None


def _wants_value(word: str, valued: frozenset[str]) -> bool:
    """Whether option `word` takes the next word as its value: a long one in `valued` without `=`, or a cluster of
    short ones (`-eo`) whose valued option ends it (`-Werror` holds its own)."""
    if word.startswith("--"):
        return word in valued
    for index, letter in enumerate(word[1:], start=2):
        if f"-{letter}" in valued:
            return index == len(word)
    return False


def test_script(command: Command, facts: Facts) -> str | None:
    """The test script a command runs (see `of_tests`), or one matching its glob (`sh *.sh`); else None."""
    from project_validator.facts.structure import SourceFile  # structure reads the profiles, which use this

    if (path := script(command)) is None:
        return None
    files = (source.path for source in facts.of(SourceFile))
    return next((found for found in files if fnmatchcase(found, path) and of_tests(found)), None)


def _from_makefile(command: Command) -> bool:
    return posixpath.basename(command.origin.path) in MAKEFILES


def _test_script_run(command: Command, facts: Facts) -> Run | None:
    """A test script CI runs, other than from a makefile recipe (the make command covers those)."""
    return tested() if not _from_makefile(command) and test_script(command, facts) else None


def _run_scripts(facts: Facts) -> Iterator[str]:
    """The test scripts CI runs, plus the build file of the unit each runs in when the script lives outside it (a
    tests/ script run from src/)."""
    from project_validator.facts.structure import BuildFile, Unit  # structure reads the profiles, which use this

    units = [unit.directory for unit in facts.of(Unit)]  # with none, `owner` gives "."
    builds = {directory_of(build.origin.path): build.origin.path for build in facts.of(BuildFile)}
    for command in facts.of(Command):
        if _from_makefile(command) or (path := test_script(command, facts)) is None:
            continue
        yield path
        tested = owner(command.directory or ".", units)  # pragma: no mutate (outside the units, `owner` gives ".")
        if owner(path, units) != tested and tested in builds:
            yield builds[tested]


TEST_SCRIPTS = test_runner(
    name="a test script",
    languages=C_FAMILY,
    how="",
    runs=_test_script_run,
    tests=Definition(found=_run_scripts, describe="scripts kept with the tests (tests/*.sh) that CI runs"),
)


__all__ = ["INTERPRETERS", "TEST_DIRECTORIES", "TEST_SCRIPTS", "of_tests", "script", "test_script"]
