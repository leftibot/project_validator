"""Fuzzing as a tool aspect.

Fuzz targets (libFuzzer, Go `FuzzXxx`) and property-based tests (Hypothesis) are kinds of test file
(`FuzzTargets`, `PropertyTests`). A fuzzer's `Definition` is the `TestFile` facts of its fuzz-target kinds.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import partial

from project_validator.components import known
from project_validator.facts import Command, Fact, Facts, Setting, resolved
from project_validator.facts.arguments import program
from project_validator.facts.testing import TestFile, TestFiles
from project_validator.facts.tools import Claim, Definition, Run, Tool, provided
from project_validator.yaml_support import turned_off

FUZZ = "fuzz"
RUNS = "runs"
LIBFUZZER_OPTION = re.compile(r"-(?:max_total_time|runs|max_len|jobs)=\d+")


@dataclass(frozen=True, slots=True, kw_only=True)
class FuzzTargets(TestFiles):
    """A kind of test file that is a fuzz target: a harness a fuzzer runs on generated inputs."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PropertyTests(TestFiles):
    """A kind of test file of property-based tests: properties checked on generated inputs, not fuzz targets."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FuzzSeeds(Fact):
    """A file giving `tool` seed inputs in code (Go's `f.Add`): a committed seed corpus."""

    tool: str


@dataclass(frozen=True, slots=True, kw_only=True)
class FuzzingService(Fact):
    """A README badge showing that `service` fuzzes the project continuously, outside the repository (OSS-Fuzz)."""

    service: str


def known_fuzz_targets() -> tuple[FuzzTargets, ...]:
    return known(FuzzTargets)


def known_property_tests() -> tuple[PropertyTests, ...]:
    return known(PropertyTests)


def fuzz_kinds() -> frozenset[str]:
    """The names of the known kinds of fuzz target."""
    return frozenset(kind.name for kind in known_fuzz_targets())


def property_kinds() -> frozenset[str]:
    """The names of the known kinds of property-based test."""
    return frozenset(kind.name for kind in known_property_tests())


def _fuzz_targets(names: frozenset[str], facts: Facts) -> Iterator[str]:
    """The paths of test files of the fuzz-target kinds `names`."""
    return (test.origin.path for test in facts.of(TestFile) if test.kind in names)


def fuzzer(
    *,
    name: str,
    languages: frozenset[str],
    how: str,
    runs: Claim,
    targets: Iterable[FuzzTargets],
    reads: tuple[str, ...] = (),
) -> Tool:
    """A fuzzer for `languages` that runs the test files of kinds `targets` (passed in: profiles call this at import,
    before the registry is complete)."""
    kinds = tuple(targets)
    names = frozenset(kind.name for kind in kinds)

    return Tool(
        name=name,
        languages=languages,
        can={FUZZ: {RUNS: how}},
        claims=runs,
        reads=reads,
        definitions={
            FUZZ: Definition(
                found=partial(_fuzz_targets, names),
                default=False,
                describe=" or ".join(kind.name for kind in kinds),
                from_test_units=True,
            )
        },
    )


def env_enabled(command: Command, name: str) -> bool:
    """Whether the command's environment sets `name` to a true value."""
    return not turned_off(command.env.get(name, "0"))


def dotnet_target(command: Command) -> bool:
    """Whether the words after `--` run `dotnet` or name a `.dll`: the fuzzed target is a .NET program."""
    argv = resolved(command)
    words = argv[argv.index("--") + 1 :] if "--" in argv else ()
    return program(words) == "dotnet" or any(word.lower().endswith(".dll") for word in words)


def fuzzed(*, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(FUZZ, RUNS, read=read, heuristic=heuristic)


__all__ = [
    "FUZZ",
    "RUNS",
    "FuzzSeeds",
    "FuzzTargets",
    "FuzzingService",
    "PropertyTests",
    "dotnet_target",
    "env_enabled",
    "fuzz_kinds",
    "fuzzed",
    "fuzzer",
    "known_fuzz_targets",
    "known_property_tests",
    "property_kinds",
]
