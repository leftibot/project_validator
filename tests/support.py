"""Helpers for building throw-away projects and contexts in tests."""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import tempfile
import textwrap
import unittest
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar
from unittest import mock

import project_validator
from project_validator import policy_tables
from project_validator.cli import main
from project_validator.core import Check, Context, Options, Project, Result, Status, reworded
from project_validator.ecosystems import BUILT_IN, C_FAMILY, Ecosystem, ecosystems_for, registered, without
from project_validator.ecosystems.c import C
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.file_formats import BINARY
from project_validator.facts import Command, Facts, Origin, Unknown, resolved
from project_validator.facts.build import Applies, BuildSetting
from project_validator.facts.expansion import script_facts
from project_validator.facts.jobs import Job
from project_validator.facts.tools import known_tools
from project_validator.judging import by_ecosystem
from project_validator.plugins import discover
from project_validator.views import console as console_view
from tests import layouts
from tests.layouts.model import ProjectLayout

FIXTURES = Path(__file__).parent / "fixtures"
PACKAGE = Path(project_validator.__file__).parent

# A format ecosystem that is not built in, for tests of the model: its files are data, not programs.
FORMAT_ECOSYSTEM = Ecosystem(
    label="Widget data", kind="format", languages=frozenset({"WDATA"}), source_suffixes={".wdata": "WDATA"}
)

requires_rich = unittest.skipUnless(console_view.available(), "rich is not installed")

NO_FILES: Mapping[str, str] = MappingProxyType({})


def package_modules() -> list[str]:
    """Every module of the package, except `__main__`, which runs the validator when imported."""
    names = (".".join(path.relative_to(PACKAGE).with_suffix("").parts) for path in PACKAGE.rglob("*.py"))
    return sorted(f"project_validator.{name}".removesuffix(".__init__") for name in names if name != "__main__")


def calls(owner: object, name: str, action: Callable[[], object]) -> int:
    """How many times `owner.name` runs during `action()`: a work bound that, unlike a time budget, does not depend
    on machine load (#541)."""
    with mock.patch.object(owner, name, autospec=True, side_effect=getattr(owner, name)) as counted:
        action()
    return counted.call_count


def earlier_score(folder: str, *arguments: str) -> Path:
    """The JSON score of a run with `arguments`, written in `folder` for a later `--compare`."""
    before = Path(folder) / "before.json"
    with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()):
        main([*arguments, "--format", "json", "--score"])
    before.write_text(output.getvalue(), encoding="utf-8")
    return before


@contextmanager
def temp_project(files: Mapping[str, str | bytes]) -> Iterator[Path]:
    """A project holding `files` (path -> text, dedented, or bytes, written as is)."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for relative, contents in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(contents, bytes):
                path.write_bytes(contents)
            else:
                path.write_text(textwrap.dedent(contents), encoding="utf-8")
        yield root


_FIXTURE_CONTEXTS: dict[tuple[Path, Options, tuple[str, ...], tuple[str, ...]], Context] = {}


def make_context(
    root: Path, options: Options | None = None, *, auxiliary: tuple[str, ...] = (), primary: tuple[str, ...] = ()
) -> Context:
    """A context for the project at `root`; a fixture's is cached and shared, as fixtures never change."""
    options = options or Options()
    key = (root, options, auxiliary, primary)
    project = Project(root, auxiliary=auxiliary, primary=primary)
    if not root.is_relative_to(FIXTURES):
        return Context(project, discover().providers, options)
    if key not in _FIXTURE_CONTEXTS:
        _FIXTURE_CONTEXTS[key] = Context(project, discover().providers, options)
    return _FIXTURE_CONTEXTS[key]


def fixture_files(name: str) -> dict[str, str]:
    directory = FIXTURES / name
    return {
        path.relative_to(directory).as_posix(): path.read_text(encoding="utf-8")
        for path in directory.rglob("*")
        if path.is_file()
    }


PROJECT_LAYOUTS = (*layouts.PROFILE_LAYOUTS, layouts.UNRECOGNISED)


def checked_ecosystems(selected: Check, layout: ProjectLayout) -> tuple[Ecosystem, ...]:
    """The ecosystems `selected` judges in a project of `layout`."""
    supported = (ecosystem for ecosystem in BUILT_IN if ecosystem.languages <= selected.languages)
    return ecosystems_for(layout.languages | layout.formats, supported)


def layouts_checked_as(selected: Check, *ecosystems: Ecosystem) -> tuple[ProjectLayout, ...]:
    """Every layout in which `selected` judges exactly `ecosystems`."""
    return tuple(layout for layout in PROJECT_LAYOUTS if checked_ecosystems(selected, layout) == ecosystems)


def c_family_layouts(selected: Check) -> tuple[ProjectLayout, ...]:
    """The layouts in which `selected` judges only C, or only C++."""
    return (*layouts_checked_as(selected, C), *layouts_checked_as(selected, CXX))


def c_family_layouts_built_with(selected: Check, build_system: str) -> tuple[ProjectLayout, ...]:
    """The layouts in which `selected` judges only C or only C++, by the rules of `build_system`.

    A layout without a C or C++ build system counts as CMake.
    """
    return tuple(
        layout
        for layout in c_family_layouts(selected)
        if next((system.name for system in CXX.build_systems if system.name in layout.build_systems), "CMake")
        == build_system
    )


C_FAMILY_LAYOUTS = tuple(layout for layout in PROJECT_LAYOUTS if layout.gets_c_family_checks)
C_FAMILY_ONLY_LAYOUTS = tuple(layout for layout in C_FAMILY_LAYOUTS if layout.languages <= C_FAMILY)
OTHER_LANGUAGE_LAYOUTS = tuple(
    layout for layout in PROJECT_LAYOUTS if layout.languages and not layout.gets_c_family_checks
)
UNRECOGNISED_LAYOUTS = tuple(layout for layout in PROJECT_LAYOUTS if not (layout.languages or layout.formats))
NON_CMAKE_C_FAMILY_LAYOUTS = tuple(layout for layout in C_FAMILY_LAYOUTS if not layout.uses_cmake)


def _first_config_file(files: tuple[str, ...], directories: tuple[str, ...], suffixes: tuple[str, ...]) -> str:
    return files[0] if files else f"{directories[0]}/ci{suffixes[0]}"


# CI provider name -> a path its configuration is found at.
# Providers also recognised by content (pre-commit.ci) are tested on their own.
CI_FILES = {
    provider.name: _first_config_file(provider.files, provider.directories, provider.suffixes)
    for provider in discover().providers
    if (provider.files or provider.directories) and provider.recognises is None
}


@contextmanager
def layout_project(
    test: unittest.TestCase, layout: ProjectLayout, files: Mapping[str, str] = NO_FILES, **sub_test: object
) -> Iterator[Path]:
    """A sub-test on a project of `layout` with `files` added; `files` win over the layout's own files."""
    with test.subTest(layout=layout.name, **sub_test), temp_project({**layout.files, **files}) as root:
        yield root


def run_in_every_layout(
    test: unittest.TestCase,
    selected: Check,
    files: Mapping[str, str],
    layouts: tuple[ProjectLayout, ...] | None = None,
    options: Options | None = None,
    auxiliary: tuple[str, ...] = (),
) -> Result:
    """The result of `selected` in each layout with `files` added; it must be the same in all.

    By default, every layout in which `selected` judges only C, or only C++.
    """
    if layouts is None:
        layouts = c_family_layouts(selected)
    results: dict[str, Result] = {}
    languages_of: dict[str, frozenset[str]] = {}
    # Formats a layout's own files bring (a CMake layout's CMake code) are left out of every layout's result.
    brought = frozenset().union(*(_brought_formats(layout) for layout in layouts), _ci_languages(files, layouts))
    for layout in layouts:
        with temp_project({**layout.files, **files}) as root:
            results[layout.name], languages_of[layout.name] = _judged_without(
                selected, root, brought, options, auxiliary
            )
    return _agreed(test, results, languages_of, layouts[0].name)


def _agreed(
    test: unittest.TestCase, results: dict[str, Result], languages_of: dict[str, frozenset[str]], first: str
) -> Result:
    """The `first` layout's result, which every layout's must equal. Layouts of different languages agree but for the
    labels naming them; layouts of the same keep theirs."""
    if len(set(languages_of.values())) > 1:
        results = {name: _without_language_labels(found, languages_of[name]) for name, found in results.items()}
    expected = results[first]
    for name, result in results.items():
        with test.subTest(layout=name):
            test.assertEqual(result, expected)
    return expected


def _judged_without(
    selected: Check, root: Path, brought: frozenset[str], options: Options | None, auxiliary: tuple[str, ...]
) -> tuple[Result, frozenset[str]]:
    """`selected`'s result at `root` without the formats `brought`, and the project's languages."""
    context = make_context(root, options, auxiliary=auxiliary)
    languages = context.structure.languages
    if (kept := _without_formats(selected.run(context), brought)) is None:
        # Several units of one ecosystem do not refold: judge again without the formats.
        with without(brought):
            kept = selected.run(make_context(root, options, auxiliary=auxiliary))
    return kept, languages


def _ci_languages(files: Mapping[str, str], layouts: Iterable[ProjectLayout]) -> frozenset[str]:
    """The labels of languages only the CI scripts in `files` bring (a Kokoro job's shell script), no layout's own."""
    scripts = {path: text for path, text in files.items() if path.startswith(("kokoro/", ".kokoro/"))}
    if not scripts:
        return frozenset()
    with temp_project(scripts) as root:
        found = make_context(root).structure.languages - frozenset().union(*(layout.languages for layout in layouts))
    return frozenset(ecosystem.label for ecosystem in registered() if ecosystem.languages & found)


_BROUGHT: dict[str, frozenset[str]] = {}


def _brought_formats(layout: ProjectLayout) -> frozenset[str]:
    """The labels of format ecosystems a layout's own files bring beside its subject (a CMake layout's CMake code)."""
    if layout.name not in _BROUGHT:
        with temp_project(layout.files) as root:
            found = make_context(root).structure.formats - layout.formats
        _BROUGHT[layout.name] = frozenset(
            ecosystem.label for ecosystem in registered() if ecosystem.kind == "format" and ecosystem.languages & found
        )
    return _BROUGHT[layout.name]


def _without_language_labels(result: Result, languages: frozenset[str]) -> Result:
    """`result` without the labels naming its languages: a layout's second language (C++ beside Python bindings)
    labels it with the languages judged (docs/rules.md, G5, #738), and layouts of different languages must agree but
    for that."""
    if len(languages) < 2:
        return result

    def unlabelled(text: str) -> str:
        parts = []
        for part in text.split("; "):
            label, mark, rest = part.partition(": ")
            names = re.split(r", | and ", re.sub(r" \([^)]*\)$", "", label))
            parts.append(rest if mark and all(name in languages for name in names) else part)
        return "; ".join(parts)

    details = tuple(reworded(unlabelled(str(detail)), detail) for detail in result.details)
    notes = tuple(reworded(unlabelled(str(note)), note) for note in result.notes)
    return replace(result, message=unlabelled(result.message), details=details, notes=notes)


def _without_formats(result: Result, labels: frozenset[str]) -> Result | None:
    """`result` without the places of the ecosystems `labels`, refolded; unchanged when it has none of them, None
    when an ecosystem kept has places in several units."""
    if not labels or not any(place.ecosystem in labels for place in result.places):
        return result
    kept = [place for place in result.places if place.ecosystem not in labels]
    by_label = {place.ecosystem: place.result for place in kept}
    if len(by_label) != len(kept):
        return None
    ecosystems = {ecosystem.label: ecosystem for ecosystem in registered()}
    return by_ecosystem({ecosystems[label]: found for label, found in by_label.items()})


WELL_CONFIGURED = fixture_files("well_configured_cpp")
BARE_PROJECT = fixture_files("bare_cpp")


def well_configured(layout: ProjectLayout) -> dict[str, str]:
    """The files of the well-configured project of `layout`'s profile."""
    return fixture_files(f"well_configured_{layout.profile}")


# Projects that pass every check that applies to their language.
WELL_CONFIGURED_PYTHON = fixture_files("well_configured_python")
WELL_CONFIGURED_RUST = fixture_files("well_configured_rust")
WELL_CONFIGURED_GO = fixture_files("well_configured_go")
WELL_CONFIGURED_JAVASCRIPT = fixture_files("well_configured_javascript")
WELL_CONFIGURED_JVM = fixture_files("well_configured_jvm")
WELL_CONFIGURED_DOTNET = fixture_files("well_configured_dotnet")
WELL_CONFIGURED_PHP = fixture_files("well_configured_php")
WELL_CONFIGURED_RUBY = fixture_files("well_configured_ruby")
WELL_CONFIGURED_SWIFT = fixture_files("well_configured_swift")

# The providers whose configuration is not parsed, only scanned heuristically.
UNSTRUCTURED_CI_FILES = {
    provider.name: CI_FILES[provider.name]
    for provider in discover().providers
    if provider.name in CI_FILES and provider.facts is None
}
GITHUB_WORKFLOW = ".github/workflows/ci.yml"
# Providers whose trigger is set outside the repository: whether they run before merge is unknown (rule 5).
OUTSIDE_TRIGGER = frozenset(
    name for name, trigger in policy_tables.load("ci_setup")["trigger"].items() if trigger.startswith("outside")
)


def assert_in_ci(test: unittest.TestCase, provider: str, result: Result, expected: Result) -> None:
    """`expected` from CI `provider`, or an error where a trigger set outside the repository runs it (unknown)."""
    if provider in OUTSIDE_TRIGGER:
        test.assertEqual(result.status, Status.UNKNOWN, result)
    else:
        test.assertEqual(result, expected)


def run_as(
    test: unittest.TestCase,
    selected: Check,
    files: dict[str, str],
    *ecosystems: Ecosystem,
    options: Options | None = None,
    auxiliary: tuple[str, ...] = (),
) -> Result:
    """The result of `selected` in every layout it judges as exactly `ecosystems`; it must be the same in all."""
    layouts = layouts_checked_as(selected, *ecosystems)
    test.assertTrue(layouts, f"no layout is judged as {[ecosystem.label for ecosystem in ecosystems]}")
    return run_in_every_layout(test, selected, files, layouts, options, auxiliary)


def run_in_layout(
    test: unittest.TestCase, name: str, selected: Check, files: Mapping[str, str], options: Options | None = None
) -> Result:
    """The result of `selected` in a project of the layout called `name` with `files` added."""
    layouts = tuple(layout for layout in PROJECT_LAYOUTS if layout.name == name)
    test.assertTrue(layouts, f"no layout is called {name}")
    return run_in_every_layout(test, selected, files, layouts, options)


class LayoutTestCase(unittest.TestCase):
    """Tests of one layout, named in the class line: `class AnsibleTests(LayoutTestCase, layout="Ansible playbook")`."""

    layout: ClassVar[str]

    def __init_subclass__(cls, *, layout: str, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.layout = layout

    def _run(self, selected: Check, files: Mapping[str, str]) -> Result:
        return run_in_layout(self, self.layout, selected, files)


def build_setting(
    name: str,
    value: str,
    *,
    path: str = "CMakeLists.txt",
    build_system: str = "CMake",
    target: str | None = None,
    requires: frozenset[str] = frozenset(),
) -> BuildSetting:
    """A build setting read from `path`, as the build files' readers give it."""
    return BuildSetting(
        origin=Origin(path=path),
        build_system=build_system,
        name=name,
        value=value,
        applies=Applies(requires=requires),
        target=target,
    )


def command(line: str, env: Mapping[str, str] = NO_FILES) -> Command:
    """The command `line` as a CI job would run it, with `env` as its environment."""
    [found] = (
        fact
        for fact in script_facts(line, job="job", origin=Origin(path="ci.yml"), env=env)
        if isinstance(fact, Command)
    )
    return found


def claimed_by_a_known_tool(argv: tuple[str, ...]) -> bool:
    """Whether a known tool claims a CI run of `argv` as providing something; unclaimed runs count for nothing."""
    run = Command(origin=Origin(path=GITHUB_WORKFLOW), job="lint", argv=argv, line=" ".join(argv))
    claims = (tool.claims(run, Facts()) for tool in known_tools())
    return any(claim is not None and any(claim.provides.values()) for claim in claims)


def evidence(*lines: str) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
    """What a CI job shows, as `platforms` reads it: `lines`, and the commands each runs as a shell script."""
    commands = tuple(
        resolved(fact)
        for line in lines
        for fact in script_facts(line, job="job", origin=Origin(path="ci.yml"))
        if isinstance(fact, Command)
    )
    return lines, commands


def uses(ecosystem: Ecosystem, *lines: str) -> bool:
    """Whether a CI job showing `lines` builds with `ecosystem` (see `Ecosystem.used_by`)."""
    return ecosystem.used_by(*evidence(*lines))


def config_facts(path: str, document: object, **files: str) -> Facts:
    """The facts of a project of `files` and `document` at `path`, written as JSON (which YAML reads)."""
    with temp_project({path: json.dumps(document), **files}) as root:
        return make_context(root).facts


def run_through(files: Mapping[str, str], line: str) -> tuple[list[tuple[str, ...]], list[str]]:
    """What CI's `line` runs in turn in a project of `files` (words, plus `@directory` when it moves), and the
    subjects of unknowns."""
    with temp_project({**files, **github_job("ubuntu-latest", line)}) as root:
        facts = make_context(root).facts
    commands = [
        (*command.argv, *((f"@{command.directory}",) if command.directory not in (None, ".") else ()))
        for command in facts.of(Command)
        if command.via
    ]
    return commands, [unknown.subject for unknown in facts.of(Unknown)]


def argvs(facts: Facts) -> list[tuple[str, ...]]:
    """Each command's arguments, in order."""
    return [found.argv for found in facts.of(Command)]


def ci_jobs(files: Mapping[str, str]) -> tuple[Job, ...]:
    """The CI jobs a project with `files` has, as the checks see them."""
    with temp_project(files) as root:
        return make_context(root).ci_analysis.jobs


def checks_named(*names: str) -> tuple[Check, ...]:
    """The checks called `names`, in that order."""
    found = {found.name: found for found in discover().checks}
    return tuple(found[name] for name in names)


# The triggers of a workflow that runs only after merge.
PUSH_TO_MAIN = {"push": {"branches": ["main"]}}


def github_job(
    runs_on: str, *steps: str, matrix: Mapping[str, object] | None = None, on: object = None
) -> dict[str, str]:
    """A GitHub workflow whose one job runs `steps`, triggered by `on` if given."""
    job: dict[str, object] = {"runs-on": runs_on, "steps": [{"run": step} for step in steps]}
    if matrix is not None:
        job["strategy"] = {"matrix": matrix}
    return {GITHUB_WORKFLOW: json.dumps({**({} if on is None else {"on": on}), "jobs": {"build": job}})}


def assert_rewriting_enforces_nothing(
    test: unittest.TestCase, run: Callable[[dict[str, str]], Result], lines: Iterable[str]
) -> None:
    """A formatter rewriting the files in CI (each of `lines`) enforces nothing, unless the job then fails on what it
    changed."""
    for line in lines:
        with test.subTest(line=line):
            test.assertEqual(run(ci(line)).status, Status.FAIL)
            test.assertEqual(run(ci(line, "git diff --exit-code")).status, Status.PASS)


def ci(*steps: str) -> dict[str, str]:
    """A GitHub workflow whose one job, on Ubuntu, runs `steps`."""
    return github_job("ubuntu-latest", *steps)


def product_result(result: Result) -> Result:
    """`result` for the product's code alone, when its tests (or named code) beside it have a place of their own
    (#714)."""
    product = [place.result for place in result.places if not place.auxiliary]
    return product[0] if len(product) == 1 and len(result.places) > 1 else result


def run_check(selected: Check, files: Mapping[str, str]) -> Result:
    """The result of `selected` in a project of `files`."""
    with temp_project(files) as root:
        return selected.run(make_context(root))


def checked_with_steps(selected: Check, files: Mapping[str, str], *steps: str) -> Result:
    """The result of `selected` in a project of `files` whose one GitHub job runs `steps`."""
    return run_check(selected, {**files, **ci(*steps)})


def said(result: Result) -> str:
    """Everything a result says: its message, its details, its notes and its places' messages, one per line."""
    places = (place.result.message for place in result.places)
    return "\n".join((result.message, *result.details, *result.notes, *places))


def facts_with_steps(files: Mapping[str, str], *steps: str) -> Facts:
    """The facts of a project of `files` whose one GitHub job runs `steps`."""
    return project_facts({**files, **ci(*steps)})


def project_facts(files: Mapping[str, str]) -> Facts:
    """The facts of a project of `files`."""
    with temp_project(files) as root:
        return make_context(root).facts


def github_action_env(uses: str, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """A GitHub workflow whose one job checks out, then uses the action `uses` with the environment `env`."""
    steps = [{"uses": "actions/checkout@v5"}, {"uses": uses, "env": dict(env or {})}]
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"lint": {"runs-on": "ubuntu-latest", "steps": steps}}})}


def github_action(uses: str, **inputs: str) -> dict[str, str]:
    """A GitHub workflow whose one job uses the action `uses`, with `inputs` if any."""
    steps = [{"uses": uses, "with": inputs} if inputs else {"uses": uses}]
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": steps}}})}


def workflow_steps(*steps: str | Mapping[str, object]) -> dict[str, str]:
    """A GitHub workflow whose one job runs `steps`: a string is a `run:` line, a mapping is the step as written."""
    parsed = [{"run": step} if isinstance(step, str) else dict(step) for step in steps]
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": parsed}}})}


def github_steps(*steps: str) -> dict[str, str]:
    """A GitHub workflow whose one job runs `steps`, each written `run: command` or `uses: action`."""
    parsed = [dict([step.split(": ", 1)]) for step in steps]
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": parsed}}})}


def _sourcehut_manifest(commands: list[str]) -> object:
    """A sourcehut manifest whose tasks each `cd` into the cloned project first."""
    tasks = [{f"task{number}": f"cd project\n{command}"} for number, command in enumerate(commands)]
    return {"image": "debian/stable", "sources": ["https://git.sr.ht/~o/project"], "tasks": tasks}


# Provider name -> the configuration document of a job that runs the commands given.
_CI_DOCUMENTS: dict[str, Callable[[list[str]], object]] = {
    "GitLab CI": lambda commands: {"test": {"script": commands}},
    "Read the Docs": lambda commands: {"version": 2, "build": {"commands": commands}},
    "Google Cloud Build": lambda commands: {
        "steps": [{"name": "ubuntu", "args": ["bash", "-c", command]} for command in commands]
    },
    "AppVeyor": lambda commands: {"image": "Ubuntu2204", "build": "off", "test_script": commands},
    "Azure Pipelines": lambda commands: {"steps": [{"script": command} for command in commands]},
    "CircleCI": lambda commands: {
        "jobs": {"test": {"docker": [{"image": "x"}], "steps": [{"run": command} for command in commands]}}
    },
    "Travis CI": lambda commands: {"script": commands},
    "Cirrus CI": lambda commands: {"task": {"container": {"image": "x"}, "script": commands}},
    "sourcehut builds": _sourcehut_manifest,
}


def ci_running(provider: str, *commands: str) -> dict[str, str]:
    """A CI configuration of `provider` (see `CI_FILES`) with a job that runs `commands`."""
    if provider == "GitHub Actions":
        return github_job("ubuntu-latest", *commands)
    if provider == "Kokoro":
        script = "kokoro/ci.sh"
        body = "#!/bin/bash\n" + "".join(f"{c}\n" for c in commands)
        return {CI_FILES[provider]: f'build_file: "project/{script}"\n', script: body}
    if (document := _CI_DOCUMENTS.get(provider)) is not None:
        return {CI_FILES[provider]: json.dumps(document(list(commands)))}
    return {CI_FILES[provider]: "".join(f"script: {command}\n" for command in commands)}


# A plugin ecosystem, not built in: detected by build file and source suffix, judged where it has rules, and listed.
ECOSYSTEM_PLUGIN = """
import re

from project_validator.ecosystems.model import BuildSystem, Ecosystem, ToolchainPatterns
from project_validator.facts.axes import versions_axis
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.tools import defined_by

CRYSTAL = Ecosystem(
    label="Crystal",
    languages=frozenset({"Crystal"}),
    build_systems=(BuildSystem(name="Shards", files=("shard.yml",), languages=frozenset({"Crystal"})),),
    source_suffixes={".cr": "Crystal"},
    toolchain=ToolchainPatterns(
        language="Crystal",
        versions=(re.compile(r"\\bcrystal:\\s*\\W?(\\d+\\.\\d+(?:\\.\\d+)?)"),),
        usage=re.compile(r"\\bcrystal\\s+spec\\b|\\bshards\\b"),
    ),
)
CRYSTAL_VERSIONS = versions_axis("Crystal version", "Crystal", frozenset({"Crystal"}))
CRYSTAL_FORMAT = format_tool(
    name="crystal tool format",
    languages=frozenset({"Crystal"}),
    can={Enforcement.CHECK: "crystal tool format --check", Enforcement.APPLY: "crystal tool format"},
    formats=flagged(("crystal", "tool", "format"), checks=("--check",)),
    style=defined_by(),
)
"""


CMAKE_PROJECT = "cmake_minimum_required(VERSION 3.21)\nproject(p LANGUAGES CXX)\n"


def in_cmake_project(
    test: unittest.TestCase, selected: Check, build: str, ci: Mapping[str, str] | None = None
) -> Result:
    """The result of `selected` in a CMake C++ project whose CMakeLists adds `build` to a bare `project()`."""
    return run_in_layout(test, "CMake C++", selected, {"CMakeLists.txt": CMAKE_PROJECT + build, **(ci or {})})


def in_meson_project(test: unittest.TestCase, selected: Check, build: str = "project('app', 'cpp')\n") -> Result:
    """The result of `selected` in a Meson C++ project with `build` as its meson.build."""
    return run_in_layout(test, "Meson C++", selected, {"meson.build": build})


def json_output(output: str, kind: str) -> Any:
    """What a JSON output of `kind` holds, checking that it names its format."""
    found = json.loads(output)
    if found.get("format") != kind:
        raise AssertionError(f"not a {kind} output: {output[:80]}")
    return found[kind]


# Checks that apply only where the project holds files of these formats; a fixture with none skips them.
CONTENT_CHECKS: Mapping[str, frozenset[str]] = {"file-soundness": BINARY}

# The best result a well-configured fixture can get from a check where no known tool of its own can pass it: Racket's
# one analyser only reports (upstream #278), which fails (docs/rules.md section 1); GraphQL operations are linted
# only by graphql-eslint, whose eslint configuration would make the fixture a JavaScript project.
CEILINGS: Mapping[tuple[str, str], Status] = {
    ("Racket", "static-analysis"): Status.FAIL,
    ("GraphQL", "static-analysis"): Status.FAIL,
}


def capped(languages: Iterable[str]) -> frozenset[str]:
    """The checks a well-configured project of `languages` cannot pass (see `CEILINGS`)."""
    found = frozenset(languages)
    return frozenset(check for language, check in CEILINGS if language in found)


def best(languages: Iterable[str], check: str) -> Status:
    """The best result a well-configured project of `languages` can get from `check`."""
    found = frozenset(languages)
    ceilings = (CEILINGS.get((language, check), Status.PASS) for language in found)
    return max(ceilings, key=lambda status: status.severity, default=Status.PASS)


_CSPROJ = (
    '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework>{more}</PropertyGroup>'
    "<ItemGroup>{references}</ItemGroup></Project>"
)


def dotnet_projects(
    props: str = "", project: str = "", other: str | None = None, *, references: str = ""
) -> dict[str, str]:
    """A .NET build: Directory.Build.props with `props`, a C# project in src/Logging with `project`, and unless
    `other` is None one in src/Web with `other`; each with items `references`."""
    files = {
        "Directory.Build.props": f"<Project><PropertyGroup>{props}</PropertyGroup></Project>",
        "src/Logging/Logging.csproj": _CSPROJ.format(more=project, references=references),
        "src/Logging/Logger.cs": "namespace Logging; public class Logger {}\n",
    }
    if other is not None:
        files["src/Web/Web.csproj"] = _CSPROJ.format(more=other, references=references)
        files["src/Web/Program.cs"] = "namespace Web; public class Program {}\n"
    return files


def git_at(root: Path, *arguments: str) -> str:
    """Run git at `root`, quietly, and return what it prints, stripped; a failure raises."""
    done = subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True)  # noqa: S603, S607 - tests
    return done.stdout.strip()


def commit_all(root: Path) -> None:
    """Commit every file at `root`."""
    git_at(root, "add", "-A")
    git_at(root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--no-gpg-sign", "-m", "c")


@dataclass(frozen=True, slots=True)
class Advised:
    """Tools CI runs that cannot fail a check, and tools that check nothing, each with why."""

    tools: tuple[tuple[str, str], ...]
    inert: tuple[tuple[str, str], ...] = ()

    def advised(self) -> tuple[tuple[str, str], ...]:
        return self.tools

    def inert_tools(self) -> tuple[tuple[str, str], ...]:
        return self.inert
