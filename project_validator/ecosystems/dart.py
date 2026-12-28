"""Dart and Flutter: built with pub, judged by the SDK versions CI runs and the `dart` and `flutter` commands it runs.

Flutter commands and SDKs count wherever their Dart counterparts do.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from project_validator import yaml_support
from project_validator.build_systems.model import standalone_package
from project_validator.core import Project
from project_validator.ecosystems.model import BuildSystem, Ecosystem, subcommands, toolchain_patterns
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import has_option, option_values, program, starts_with
from project_validator.facts.axes import versions_axis
from project_validator.facts.coverage import Granularity, coverage_tool, measured
from project_validator.facts.dependencies import Lock, PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.expansion import Action
from project_validator.facts.formatting import Enforcement, format_tool, formatted
from project_validator.facts.outputs import directory_output
from project_validator.facts.practices import Practice, PracticeName, Wording, always, required, requirement_reader
from project_validator.facts.shell import split_words
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import Condition, Run, defined_by, starts, when
from project_validator.text import line_pattern
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners

DART = frozenset({"Dart"})
PUBSPEC = "pubspec.yaml"
ANALYSIS_OPTIONS = "analysis_options.yaml"


def _pubspec(text: str) -> Mapping[str, object]:
    """A pubspec as a mapping; raises `YamlError` (a ValueError) if it does not parse."""
    document = yaml_support.load(text)
    return document if isinstance(document, Mapping) else {}


def _workspace_members(text: str) -> tuple[str, ...]:
    """The packages of a pub workspace (`workspace:` in the root pubspec), each its own unit."""
    try:
        members = _pubspec(text).get("workspace")
    except ValueError:
        return ()
    return tuple(str(member) for member in members) if isinstance(members, list) else ()


def _build_beside_pubspec(directory: Path) -> bool:
    return directory.name == "build" and (directory.parent / PUBSPEC).is_file()


PUB = BuildSystem(
    name="pub",
    files=(PUBSPEC,),
    languages=DART,
    members=_workspace_members,
    is_build_tree=_build_beside_pubspec,
    standalone=standalone_package,
)


def _dart(*subcommands: str) -> Condition:
    """Whether a command is `dart`, `flutter` or `dart run` with one of `subcommands`."""
    prefixes = tuple((tool, subcommand) for tool in ("dart", "flutter") for subcommand in subcommands)
    return starts(*prefixes, *(("dart", "run", subcommand) for subcommand in subcommands))


# --- Tests and coverage -------------------------------------------------------------------------------------------

DART_TEST_FILES = TestFiles(
    name="test(), testWidgets() or group() calls in test/**/*_test.dart (or integration_test/)",
    languages=DART,
    path=re.compile(r"(?:^|/)(?:integration_)?test/.+_test\.dart$"),
    contains=re.compile(r"\b(?:test|testWidgets|testGoldens|group)\s*\("),
)

_RUNS_TESTS = starts(("dart", "test"), ("flutter", "test"), ("dart", "run", "test"), ("very_good", "test"))

DART_TEST = test_runner(
    name="dart test",
    languages=DART,
    how="dart test (or flutter test)",
    runs=when(_RUNS_TESTS, tested),
    tests=tests_of(DART_TEST_FILES.name),
)


def _test_coverage(command: Command, _facts: Facts) -> Run | None:
    """Test runs with `--coverage` (or `coverage:test_with_coverage`) measure lines, and branches with
    `--branch-coverage`."""
    argv = resolved(command)
    collects = starts_with(argv, ("dart", "run", "coverage:test_with_coverage"), ("very_good", "test"))
    if collects is None and not (_RUNS_TESTS(command) and has_option(argv, "--coverage")):
        return None
    if collects is not None and program(argv) == "very_good" and not has_option(argv, "--coverage"):
        return None
    branches = Granularity.BRANCH if has_option(argv, "--branch-coverage") else None
    return measured(Granularity.LINE, branches)


DART_COVERAGE = coverage_tool(
    name="dart test --coverage",
    languages=DART,
    can={
        Granularity.LINE: "dart test --coverage=coverage (or flutter test --coverage)",
        Granularity.BRANCH: "dart test --coverage=coverage --branch-coverage (or flutter test --coverage "
        "--branch-coverage)",
    },
    measures=_test_coverage,
)


# --- Formatting ---------------------------------------------------------------------------------------------------


def _dart_format(command: Command, facts: Facts) -> Run | None:
    """`dart format --set-exit-if-changed` checks; `--output=none` alone only lists; plain `dart format` rewrites."""
    argv = resolved(command)
    if starts_with(argv, ("dart", "format")) is None:
        return None
    if has_option(argv, "--set-exit-if-changed"):
        return formatted(command, facts, checks=True)
    if any(value in ("none", "show", "json") for value in option_values(argv, "--output", "-o")):
        return None
    return formatted(command, facts, checks=False)


# dart format has no settings but a page width in analysis_options.yaml.
DART_FORMAT = format_tool(
    name="dart format",
    languages=DART,
    can={Enforcement.CHECK: "dart format --output=none --set-exit-if-changed .", Enforcement.APPLY: "dart format ."},
    formats=_dart_format,
    style=defined_by(),
)


# --- Warnings and analysis ------------------------------------------------------------------------------------------


# The analyzer gives compiler-like warnings; a lint set adds real lints. Included as a value or list, or rules listed
# under `linter: rules:`.
LINT_SET = line_pattern(
    "a lint set in analysis_options.yaml",
    r"^include:\s*(?:\n\s*-\s*)?package:(?:lints/recommended|flutter_lints/flutter|very_good_analysis/analysis_options"
    r"|lint/(?:strict|analysis_options|package)|pedantic/analysis_options|dart_flutter_team_lints/analysis_options)"
    r"|^linter:\s*\n\s+rules:\s*\n\s+-\s*\w",
)
ANALYZE = line_pattern("dart analyze", r"\b(?:dart|flutter)\s+analyze\b")
# `dart analyze` fails on warnings; `--fatal-infos` also on lints. `flutter analyze` does both by default unless
# `--no-fatal-…` (upstream #487).
FATAL_INFOS = line_pattern(
    "--fatal-infos",
    r"\b(?:dart|flutter)\s+analyze\b[^\n]*\s--fatal-infos\b"
    r"|\bflutter\s+analyze\b(?![^\n]*\s--no-fatal-(?:infos|warnings)\b)",
)

ANALYSIS_OPTIONS_READER = requirement_reader("Dart analysis options", (ANALYSIS_OPTIONS,), (required(LINT_SET),))

WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=DART,
    requirements=always(required(LINT_SET), required(ANALYZE, in_files=False)),
    reads=(ANALYSIS_OPTIONS_READER.name,),
    words=Wording(
        kind="Dart analyzer settings",
        hint="include package:lints/recommended.yaml (or flutter_lints, very_good_analysis) in analysis_options.yaml "
        "and run dart analyze in CI",
        searched="analysis_options.yaml and CI configuration",
    ),
)
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=DART,
    requirements=always(required(FATAL_INFOS, in_files=False)),
    words=Wording(kind="warnings as errors", hint="run dart analyze --fatal-infos (or flutter analyze) in CI"),
)

DART_ANALYZE = analyzer(
    name="dart analyze",
    languages=DART,
    how="dart analyze (or flutter analyze)",
    analyses=when(_dart("analyze"), analysed),
    rules=defined_by(files=(ANALYSIS_OPTIONS_READER.name,)),
)
CUSTOM_LINT = analyzer(
    name="custom_lint",
    languages=DART,
    how="dart run custom_lint",
    analyses=when(starts(("dart", "run", "custom_lint"), ("flutter", "pub", "run", "custom_lint")), analysed),
)
DCM = analyzer(name="DCM", languages=DART, how="dcm analyze lib", analyses=when(starts(("dcm", "analyze")), analysed))

# semgrep reads Dart; CodeQL and GitLab SAST do not.
SECURITY_SCANNERS = multi_language_scanners(DART)
# osv-scanner and trivy read pubspec.lock; snyk and GitLab Dependency Scanning do not.
AUDITORS = multi_ecosystem_audits(DART)

FUNCTION_LENGTH_LIMITERS = function_length_limiters(DART)


# --- Dependencies and outputs -------------------------------------------------------------------------------------


def _declares(_path: str, text: str) -> bool:
    pubspec = _pubspec(text)
    return any(isinstance(pubspec.get(key), Mapping) and pubspec[key] for key in ("dependencies", "dev_dependencies"))


def _publishable(text: str) -> bool:
    return str(_pubspec(text).get("publish_to", "")).strip("'\"") != "none"


# pub's guidance: applications commit pubspec.lock, publishable packages do not.
PUBSPEC_DEPENDENCIES = manifest_reader(
    name="pubspec dependencies",
    manager="pub",
    files=(PUBSPEC,),
    declares=_declares,
    application=lambda _path, text: not _publishable(text),
    library=lambda _path, text: _publishable(text),
)
PUBSPEC_LOCK = lockfile_reader(manager="pub", files=("pubspec.lock",))
PUB_PACKAGES = PackageManager(
    name="pub",
    languages=DART,
    lock=Lock.APPLICATIONS,
    lock_hint="commit pubspec.lock (an application, with publish_to: none; a package that may be published leaves it "
    "out)",
)

DART_TOOL = directory_output(
    ".dart_tool", languages=DART, artifacts=("build/",), hint="consider ignoring .dart_tool/ (and build/ and coverage/)"
)


# --- Recognition and toolchains -----------------------------------------------------------------------------------

_SDK = r"(\d+\.\d+(?:\.\d+)?|stable|beta|dev|main)"
_FLUTTER = r"(\d+\.\d+(?:\.\d+)?)"

# The `dart` image names a Dart SDK; the cirruslabs image a Flutter SDK.
_SDK_VERSIONS = (
    (re.compile(rf"\bdart:{_SDK}\b"), "Dart {}"),
    (re.compile(rf"\bcirruslabs/flutter:{_FLUTTER}"), "Flutter {}"),
)
_CHANNELS = frozenset({"stable", "beta", "dev", "main", "master"})


def _known(value: str | None) -> str | None:
    """An input's value, unless empty or an unsubstituted expression."""
    value = (value or "").strip().strip("\"'")
    return value if value and "${{" not in value else None


def _setup_dart(inputs: Mapping[str, str]) -> str | None:
    """dart-lang/setup-dart's `sdk` (`3.5`, `stable`), default stable."""
    return f"Dart {_known(inputs.get('sdk')) or 'stable'}"


def _flutter_action(inputs: Mapping[str, str]) -> str | None:
    """subosito/flutter-action's `flutter-version`, else its `channel`, else stable."""
    version = _known(inputs.get("flutter-version"))
    channel = _known(inputs.get("channel"))
    if version:
        return f"Flutter {version}"
    return f"Flutter {channel if channel in _CHANNELS else 'stable'}"


# A Flutter pubspec, and the platform runner directories `flutter create` writes beside it, which Flutter owns.
_FLUTTER_SECTION = re.compile(r"^flutter:|^\s+sdk:\s*flutter\s*$", re.MULTILINE)
_FLUTTER_PLATFORMS = ("android", "ios", "linux", "macos", "windows", "web")


def _flutter_platforms(project: Project) -> frozenset[str]:
    """The platform runner directories of each Flutter app or plugin in the project."""
    found: set[str] = set()
    for path in project.files():
        pubspec = PurePosixPath(path)
        if pubspec.name == "pubspec.yaml" and _FLUTTER_SECTION.search(project.read_text(path)):
            found.update(str(pubspec.parent / platform) for platform in _FLUTTER_PLATFORMS)
    return frozenset(found)


DART_ECOSYSTEM = Ecosystem(
    label="Dart",
    links={"Dart": "https://dart.dev/"},
    languages=DART,
    build_systems=(PUB,),
    source_suffixes={".dart": "Dart"},
    generated_directories=_flutter_platforms,
    toolchain=toolchain_patterns(
        "Dart",
        programs=(
            *subcommands("dart", "test", "analyze", "format", "pub", "run", "compile", "fix", "doc"),
            *subcommands("flutter", "test", "analyze", "pub", "build", "run", "doc", "gen-l10n"),
            ("very_good", "test"),
        ),
        actions=("flutter-action",),
        setup=("dart",),
        labelled=_SDK_VERSIONS,
        steps=(("dart-lang/setup-dart", _setup_dart), ("subosito/flutter-action", _flutter_action)),
    ),
)

DART_VERSIONS = versions_axis("Dart or Flutter SDK version", "Dart", DART)


def _emulator_script(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """android-emulator-runner runs each `script` line in its own shell, so a `cd` lasts only to the line's end."""
    back = ("cd", posixpath.join("$GITHUB_WORKSPACE", inputs.get("working-directory") or "."))
    found: list[tuple[str, ...]] = []
    for line in inputs.get("script", "").splitlines():
        argvs = [argv for part in line.split("&&") if (argv := split_words(part, comments=True))]
        found += [*argvs, back] if any(argv[:1] == ("cd",) for argv in argvs) else argvs
    return tuple(found)


ANDROID_EMULATOR = Action(name="reactivecircus/android-emulator-runner", runs=_emulator_script)
