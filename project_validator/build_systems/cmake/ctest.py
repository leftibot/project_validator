"""C and C++ tests: registered with CTest in the CMake files, which ctest runs, or built into a test executable, which
a custom target (`COMMAND $<TARGET_FILE:tests>`) or CI (`./bin/app --run-unittests`) runs."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.build_systems.cmake.build import in_cmake_build_tree, target_run
from project_validator.build_systems.cmake.commands import target_of
from project_validator.build_systems.cmake.conditions import LANGUAGE_NAMES
from project_validator.facts import Command, Facts, Setting, resolved
from project_validator.facts.arguments import option_values, program, starts_with
from project_validator.facts.testing import test_runner, tested
from project_validator.facts.tools import Definition, Run


def _registered(facts: Facts) -> Iterator[str]:
    """The CMake files that register tests, once a CMake file enables CTest."""
    if facts.where(Setting, tool="CTest", key="enables"):
        yield from (found.path for found in facts.where(Setting, tool="CTest", key="registers"))


def _placeholders(facts: Facts) -> Iterator[tuple[str, str]]:
    """CTest tests that cannot fail (`COMMAND true`) or whose executable's tests are all empty (upstream #583), once
    CTest is enabled."""
    if not facts.where(Setting, tool="CTest", key="enables"):
        return
    for found in facts.where(Setting, tool="CTest", key="placeholder"):
        name, *command = (str(word) for word in found.value) if isinstance(found.value, tuple) else ("",)
        yield found.path, f"{found.origin}: the CTest test {name} runs `{' '.join(command)}`, which tests nothing"
    for found in facts.where(Setting, tool="CTest", key="empty"):
        executable, *sources = (str(word) for word in found.value) if isinstance(found.value, tuple) else ("",)
        yield found.path, f"{found.origin}: the tests {executable} runs all have empty bodies ({', '.join(sources)})"


def _ctest(command: Command, facts: Facts) -> Run | None:
    """ctest, `cmake --build … --target test` (or RUN_TESTS), `cmake --workflow`, and the `test` target of a build
    tree the job configures with CMake (`make test`, `ninja -C build test`; upstream #798)."""
    argv = resolved(command)
    if starts_with(argv, ("ctest",)):
        return tested()
    if (run := target_run(command)) is not None:
        directory, built = run
        return tested() if "test" in built and in_cmake_build_tree(command, facts, directory) else None
    if not starts_with(argv, ("cmake",)):
        return None
    if "--workflow" in argv:
        return tested()
    # A configure takes no target: only `cmake --build` names one.
    return tested() if {"test", "RUN_TESTS"} & set(option_values(argv, "--target", "-t")) else None


CTEST = test_runner(
    name="ctest",
    # ctest runs the tests of whatever CMake builds.
    languages=frozenset(LANGUAGE_NAMES.values()),
    how="ctest",
    runs=_ctest,
    tests=Definition(
        found=_registered,
        default=False,
        from_test_units=True,
        describe="tests registered with CTest (enable_testing(), then add_test or a *_discover_tests call)",
        placeholders=_placeholders,
    ),
    reads=("CMake",),
)


_OPTION_WORDS = tuple(policy_tables.load("tests")["test_executables"]["option_words"])


def _executable(command: Command, word: str) -> str | None:
    """The executable target `word` names: in a custom target, `$<TARGET_FILE:name>` or the bare target name; in CI,
    a file named by path (`./bin/app`), not a program on the PATH."""
    if target_of(word) != word:
        return target_of(word)
    path = PurePosixPath(command.origin.path)
    if path.name == "CMakeLists.txt" or path.suffix == ".cmake":
        return word
    return program((word,)) if "/" in word or "\\" in word else None


def _test_executable(command: Command, facts: Facts) -> Run | None:
    """A run of a test executable: one built from test sources alone, with any arguments; one built with product
    sources too, only with an option asking for the tests (`policy/tests.toml`)."""
    argv = resolved(command)
    name = _executable(command, argv[0]) if argv else None
    if name is None:
        return None
    for found in facts.where(Setting, tool="CMake", key="test executable"):
        target, dedicated = found.value if isinstance(found.value, tuple) else ("", False)
        if target != name:
            continue
        options = (word.lower() for word in argv[1:] if word.startswith("-"))
        if dedicated or any(word in option for option in options for word in _OPTION_WORDS):
            return tested()
    return None


def _test_executables(facts: Facts) -> Iterator[str]:
    """The CMake files that build executables of test sources."""
    yield from (found.path for found in facts.where(Setting, tool="CMake", key="test executable"))


TEST_EXECUTABLES = test_runner(
    name="a test executable",
    languages=frozenset(LANGUAGE_NAMES.values()),
    how="a test executable",
    runs=_test_executable,
    tests=Definition(
        found=_test_executables,
        default=False,
        from_test_units=True,
        describe="test executables (add_executable of test sources) that a custom target or CI runs",
    ),
    reads=("CMake",),
)
