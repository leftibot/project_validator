"""decent_ci, a self-hosted CI: a machine set up for a repository tests the branches, releases and pull requests that
hold its files, `.decent_ci.yaml` and one per OS, OS release or distribution, read in that order, each over the last
(its `lib/configuration.rb`). Each `compilers` entry is a job running what decent_ci's code runs for it (upstream
#779): a CMake configure, build and CTest (`lib/cmake.rb`), lcov (`lib/lcov.rb`), cppcheck or a custom check."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

from project_validator.ci import CiProvider, Load
from project_validator.facts import CiJob, Fact, Origin, Unknown
from project_validator.facts.exit_status import AFTER_MERGE, POSIX
from project_validator.facts.expansion import advised, script_facts
from project_validator.facts.shell import quoted
from project_validator.facts.tools import ABOVE_THRESHOLD, TOLERATES_FAILURES

_SHARED = ".decent_ci.yaml"
_OS = {"Linux": "linux", "Windows": "windows", "MacOS": "macos"}
# Its defaults (`lib/configuration.rb`): tests fail the status only when this share or fewer pass; coverage below
# the warn limit fails it.
_TEST_WARN_LIMIT = 90.0
_COVERAGE_WARN_LIMIT = 75.0
# The entries that only analyse: their findings of type `error` alone fail the status (`lib/potentialbuild.rb`).
_ANALYSERS = frozenset({"cppcheck", "custom_check"})


def _settings(path: str, document: Mapping[object, object], load: Load) -> dict[object, object]:
    """The file's settings over those of the files read before it: the shared file, then the OS's."""
    found: dict[object, object] = {}
    parts = path.split("-")
    for before in ("-".join(parts[:end]) + ".yaml" for end in range(1, len(parts))):
        if isinstance(earlier := load(before), Mapping):
            found.update(earlier)
    return found | dict(document)


def _words(value: object) -> str:
    return "" if value is None else str(value)


def _limit(settings: Mapping[object, object]) -> float | str:
    """The share of tests that must pass (`test_warn_limit`, 90 by default), or the text of one that is no share
    (`90%`, `true`), which is not read (#779)."""
    given = settings.get("test_warn_limit", _TEST_WARN_LIMIT)
    if isinstance(given, bool):
        return str(given).lower()
    return given if isinstance(given, int | float) else str(given)


def _built(entry: Mapping[object, object], settings: Mapping[object, object]) -> Iterator[tuple[str, str, str]]:
    """Each (line, directory, why it can't fail as a test would) a build entry runs, in `lib/cmake.rb`'s order."""
    build_type = _words(entry.get("build_type")) or "Release"
    flags = _words(entry.get("cmake_extra_flags"))
    yield f"cmake .. {flags} -DCMAKE_BUILD_TYPE:STRING={build_type}", "build", ""
    yield f"cmake --build . --config {build_type}", "build", ""
    if isinstance(given := _limit(settings), str):
        tolerated = (
            f"{TOLERATES_FAILURES}: decent_ci fails it only when the share test_warn_limit gives ({given}, not read) "
            "or fewer pass"
        )
    elif given < 100:  # pragma: no mutate (at 100 no run passes: the same as failing on any test)
        tolerated = f"{TOLERATES_FAILURES}: decent_ci fails it only when {given:g}% or fewer pass (test_warn_limit)"
    else:
        tolerated = ""
    yield f"ctest -D ExperimentalTest -C {build_type} {_words(entry.get('ctest_filter'))}", "build", tolerated
    if entry.get("coverage_enabled") is True:
        base = quoted(f"../{_words(entry.get('coverage_base_dir'))}")
        warn = _words(entry.get("coverage_warn_limit")) or f"{_COVERAGE_WARN_LIMIT:g}"
        yield f"lcov -c -d . -o lcov.output --no-external --base-directory {base}", "build", ""
        yield f"genhtml lcov.output -o lcov-html --fail-under-lines {warn}", "build", ""


def _analysed(entry: Mapping[object, object]) -> Iterator[tuple[str, str, str]]:
    """What a cppcheck or custom check entry runs (`lib/cppcheck.rb`, `lib/custom_check.rb`), from the checkout."""
    if entry.get("name") == "cppcheck":
        yield f"cppcheck --error-exitcode=1 {_words(entry.get('compiler_extra_flags'))} .", ".", ABOVE_THRESHOLD
        return
    commands = entry.get("commands")
    for command in commands if isinstance(commands, list) else ():
        yield f"{command} build", ".", ABOVE_THRESHOLD


def _shared_on(load: Load) -> list[tuple[str, Mapping[object, object]]]:
    """The OSes the shared file's builds run on, each with its file's settings: each an OS file names that adds no
    builds of its own; when no OS file is there, an OS not known (#779)."""
    files = {os: found for name, os in _OS.items() if isinstance(found := load(f".decent_ci-{name}.yaml"), Mapping)}
    return [(os, found) for os, found in files.items() if "compilers" not in found] if files else [("unknown", {})]


def decent_ci_facts(path: str, document: object, load: Load) -> Iterator[Fact]:
    """The jobs of the `compilers` entries of a decent_ci file, on the OS its name gives (the shared file's, on each
    OS it is read for)."""
    if not isinstance(document, Mapping) or not isinstance(entries := document.get("compilers"), list):
        return
    if path != _SHARED:
        os = _OS.get(path.removesuffix(".yaml").split("-")[1], "unknown")
        yield from _jobs(path, entries, _settings(path, document, load), os, "")
        return
    oses = _shared_on(load)
    for os, settings in oses:
        # decent_ci reads the shared file, then the OS's over it.
        yield from _jobs(path, entries, dict(document) | dict(settings), os, f"{os}#" if len(oses) > 1 else "")


def _jobs(path: str, entries: list[object], settings: Mapping[object, object], os: str, tag: str) -> Iterator[Fact]:
    """A job per `compilers` entry, and what it runs: each line in its own `sh -c`, as `lib/runners.rb` runs it."""
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            continue
        job = f"{path}#{tag}{index}"
        name = _words(entry.get("name"))
        origin = Origin(path=path, at=("compilers", index))
        yield CiJob(
            origin=origin,
            id=job,
            provider=DECENT_CI.name,
            name=f"{name} {_words(entry.get('version'))}".strip(),
            os=os,
            matrix={"compiler": name},
        )
        if name not in _ANALYSERS and isinstance(shown := _limit(settings), str):
            # Whether its tests may fail is not known: the share it lets fail is not read (#779).
            yield Unknown(
                origin=origin,
                subject="the share of tests decent_ci lets fail",
                reason=f"test_warn_limit: {shown}",
                job=job,
            )
        late = f"{AFTER_MERGE} (decent_ci's release_only: a release)" if entry.get("release_only") is True else ""
        runs = _analysed(entry) if name in _ANALYSERS else _built(entry, settings)
        for line, directory, why in runs:
            yield from advised(
                script_facts(line, job=job, origin=origin, directory=directory, shell=POSIX), late or why
            )


DECENT_CI = CiProvider(
    name="decent_ci", root_names=re.compile(r"\.decent_ci(?:-[\w.]+){0,2}\.yaml"), facts=decent_ci_facts
)
