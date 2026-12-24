"""Swift: SwiftPM or Xcode, and the Swift and Xcode versions CI runs.

Package.swift and the Xcode project hold the build settings, so they count as evidence of what CI builds.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.build_configurations import build_type_kinds
from project_validator.build_systems.bazel.build import BAZEL
from project_validator.build_systems.model import standalone_package
from project_validator.core import Detail
from project_validator.ecosystems.model import BuildSystem, Ecosystem, setting_pattern, subcommands, toolchain_patterns
from project_validator.facts import Command, Fact, Facts, Setting, Unknown, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import has_option, option_values, starts_with
from project_validator.facts.axes import versions_axis
from project_validator.facts.coverage import Granularity, coverage_tool, measured
from project_validator.facts.dependencies import Lock, PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.expansion import Action
from project_validator.facts.formatting import Enforcement, changes_kept, flagged, format_tool, formatted
from project_validator.facts.fuzzing import LIBFUZZER_OPTION, FuzzTargets, PropertyTests, fuzzed, fuzzer
from project_validator.facts.limits import Rule, limiter, unlimited
from project_validator.facts.mutation import mutated, mutation_tool
from project_validator.facts.outputs import BuildOutput, directories, ignored_at_top_level
from project_validator.facts.practices import Practice, PracticeName, Wording, always, required, requirement_reader
from project_validator.facts.settings import (
    SettingsReader,
    file_reader,
    json_settings,
    matched_settings,
    settings,
    xml_root,
    yaml_settings,
)
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import (
    BY_SETTINGS,
    Run,
    all_of,
    any_of,
    defined_by,
    setting_off,
    settings_read,
    starts,
    unless_off,
    when,
    with_option,
)
from project_validator.text import pattern
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners

SWIFT_LANGUAGE = "Swift"
SWIFT_ONLY = frozenset({SWIFT_LANGUAGE})
PACKAGE_SWIFT = "Package.swift"


def swiftpm_build_types(command: Command) -> frozenset[str]:
    """The configuration `swift build`, `test` or `run` uses: `-c`/`--configuration`, else debug."""
    argv = resolved(command)
    if argv[:1] != ("swift",) or len(argv) < 2 or argv[1] not in ("build", "test", "run"):
        return frozenset()
    return build_type_kinds(*(option_values(argv, "-c", "--configuration") or ["debug"]))


def xcode_build_types(command: Command) -> frozenset[str]:
    """xcodebuild's `-configuration`, if named (otherwise the scheme decides)."""
    argv = resolved(command)
    return build_type_kinds(*option_values(argv, "-configuration")) if argv[:1] == ("xcodebuild",) else frozenset()


SWIFTPM = BuildSystem(
    name="SwiftPM",
    files=(PACKAGE_SWIFT,),
    languages=SWIFT_ONLY,
    build_types=swiftpm_build_types,
    standalone=standalone_package,
)
SWIFTPM_BUILD_DIRECTORY = BuildOutput(
    name="the .build directory",
    languages=SWIFT_ONLY,
    build_systems=frozenset({"SwiftPM"}),
    globs=ignored_at_top_level(r"\.build"),
    paths=directories(".build"),
    hint="consider ignoring .build/",
    artifacts=(".build/",),
)
XCODE = BuildSystem(
    name="Xcode",
    files=("*.xcodeproj/", "*.xcworkspace/"),
    languages=SWIFT_ONLY,
    build_types=xcode_build_types,
)
XCODE_DATA = BuildOutput(
    name="Xcode's user data and derived data",
    languages=SWIFT_ONLY,
    build_systems=frozenset({"Xcode"}),
    globs=ignored_at_top_level(r"xcuserdata|DerivedData"),
    paths=directories("xcuserdata", "DerivedData"),
    hint="consider ignoring xcuserdata/ and DerivedData/",
    artifacts=("xcuserdata/", "DerivedData/"),
)
# Xcode keeps build settings and schemes inside the project directory.
XCODE_SETTINGS = re.compile(r"\.xc(?:odeproj|workspace)/(?:.+/)?(?:project\.pbxproj|[^/]+\.xcscheme)$")


SWIFT_FORMAT_FILES = file_reader("swift-format", (".swift-format",))
SWIFTFORMAT_FILES = file_reader("SwiftFormat", (".swiftformat",))


def _swift_format(command: Command, facts: Facts) -> Run | None:
    """`swift format lint --strict` (or `-s`) checks (plain `lint` only warns); `swift format -i` applies."""
    argv = resolved(command)
    prefix = starts_with(argv, ("swift", "format"), ("swift-format",))
    if prefix is None:
        return None
    words = argv[len(prefix) :]
    if words[:1] == ("lint",):
        return formatted(command, facts, checks=has_option(argv, "--strict", "-s"), applies=False)
    return formatted(command, facts, checks=False, applies=has_option(argv, "-i", "--in-place"))


# swift-format and SwiftFormat work without configuration; their lint modes fail only when told to.
SWIFT_FORMAT = format_tool(
    name="swift-format",
    languages=SWIFT_ONLY,
    can={Enforcement.CHECK: "swift format lint --strict", Enforcement.APPLY: "swift format -i"},
    formats=_swift_format,
    style=defined_by(files=("swift-format",)),
)
SWIFTFORMAT = format_tool(
    name="SwiftFormat",
    languages=SWIFT_ONLY,
    can={Enforcement.CHECK: "swiftformat --lint", Enforcement.APPLY: "swiftformat"},
    formats=flagged(("swiftformat",), checks=("--lint",)),
    style=defined_by(files=("SwiftFormat",)),
)

MUTER_SETTINGS = file_reader("Muter", ("muter.conf.yml",))

MUTER = mutation_tool(
    name="Muter",
    languages=SWIFT_ONLY,
    how="muter",
    runs=when(starts(("muter",)), mutated),
    defined=defined_by(files=(MUTER_SETTINGS.name,)),
)

SWIFT_TEST_FILES = TestFiles(
    name="XCTestCase classes or Swift Testing @Test functions",
    languages=SWIFT_ONLY,
    path=re.compile(r"\.swift$"),
    contains=re.compile(r"\bXCTestCase\b|^\s*@(?:Test|Suite)\b", re.MULTILINE),
)


_XCODEBUILD_TESTS = all_of(starts(("xcodebuild",)), with_option("test", "test-without-building"))
_swift_tests = when(any_of(starts(("swift", "test")), _XCODEBUILD_TESTS), tested)


SWIFT_TESTS = test_runner(
    name="swift test or xcodebuild test",
    languages=SWIFT_ONLY,
    how="swift test or xcodebuild test",
    runs=_swift_tests,
    tests=tests_of(SWIFT_TEST_FILES.name),
)


_swift_test = when(
    all_of(starts(("swift", "test")), with_option("--enable-code-coverage")),
    lambda: measured(Granularity.LINE, Granularity.REGION),
)


def _read_xcode_settings(path: str, text: str) -> Iterator[Fact]:
    """A scheme's test action attributes, or a test plan's options."""
    if path.endswith(".xctestplan"):
        yield from json_settings("Xcode", path, text)
        return
    root = xml_root("Xcode", path, text)
    if isinstance(root, Unknown):
        yield root
        return
    for action in root.iter("TestAction"):
        yield from settings("Xcode", path, ((f"TestAction.{name}", value) for name, value in action.attrib.items()))


XCODE_TEST_SETTINGS = SettingsReader(name="Xcode", files=("*.xcscheme", "*.xctestplan"), read=_read_xcode_settings)


def _turns_on_coverage(setting: Setting) -> bool:
    if setting.key == "TestAction.codeCoverageEnabled":
        return setting.value == "YES"
    return setting.key.startswith("defaultOptions.codeCoverage") and setting.value is not False


def _xcodebuild(command: Command, facts: Facts) -> Run | None:
    """`xcodebuild test`, with coverage on via options, its scheme (any, if unnamed) or a test plan."""
    argv = resolved(command)
    if not _XCODEBUILD_TESTS(command):
        return None
    if "YES" in option_values(argv, "-enableCodeCoverage"):
        return measured(Granularity.LINE, Granularity.REGION)
    schemes = tuple(f"/{name}.xcscheme" for name in option_values(argv, "-scheme")) or (".xcscheme",)
    read = [
        setting
        for setting in facts.settings("Xcode")
        if setting.path.endswith((*schemes, ".xctestplan")) and _turns_on_coverage(setting)
    ]
    return measured(Granularity.LINE, Granularity.REGION, read=read) if read else None


SWIFTPM_COVERAGE = coverage_tool(
    name="swift test",
    languages=SWIFT_ONLY,
    can={
        Granularity.LINE: "swift test --enable-code-coverage",
        Granularity.REGION: "swift test --enable-code-coverage",
    },
    measures=_swift_test,
)
XCODE_COVERAGE = coverage_tool(
    name="Xcode",
    languages=SWIFT_ONLY,
    can={
        Granularity.LINE: "xcodebuild test -enableCodeCoverage YES",
        Granularity.REGION: "xcodebuild test -enableCodeCoverage YES",
    },
    measures=_xcodebuild,
    reads=("Xcode",),
)

RUNS_SWIFTLINT = r"(?<![\w-])swiftlint\b(?!\.yml)(?![^\n]*\s(?:--fix|autocorrect)\b)|\bSwiftLintPlugin\b"
SWIFTLINT = pattern("SwiftLint", RUNS_SWIFTLINT)
COMPLETE_CONCURRENCY = pattern(
    "complete concurrency checking",
    # Swift 6 tools check completely unless the package pins an older language mode (`[.v5]`).
    r"swift-tools-version:\s*6(?![\s\S]*\bswiftLanguage(?:Modes|Versions)\s*:\s*\[\s*\.v[45]\b)"
    r"|\bswiftLanguageModes?\s*:\s*\[\s*\.v6|-strict-concurrency=complete"
    r"|\bStrictConcurrency\b|\bSWIFT_STRICT_CONCURRENCY\s*=\s*complete\b|\bSWIFT_VERSION\s*=\s*6",
)


# SwiftPM's manifest, Xcode's settings, and Bazel's copts in BUILD files or Starlark macros (upstream #207).
SWIFT_BUILD_SETTINGS_FILES = (PACKAGE_SWIFT, "*.pbxproj", "*.xcconfig", "*.xcscheme", "BUILD", "BUILD.bazel", "*.bzl")
_SWIFT_WARNINGS = (required(SWIFTLINT, tools=("SwiftLint",)), required(COMPLETE_CONCURRENCY))
WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=SWIFT_ONLY,
    requirements=always(*_SWIFT_WARNINGS),
    reads=("Swift build settings",),
    words=Wording(
        kind="Swift warning settings",
        hint="run SwiftLint and check concurrency completely (Swift 6 language mode, or -strict-concurrency=complete)",
    ),
)

_SWIFT_WARNINGS_AS_ERRORS = (
    required(
        pattern(
            "-warnings-as-errors",
            r"(?<![\w.-])-warnings-as-errors\b|\btreatAllWarnings\s*\(\s*as:\s*\.error\b"
            r"|\bSWIFT_TREAT_WARNINGS_AS_ERRORS\s*=\s*YES\b",
        )
    ),
)
# A string, the tools-version line (a declaring first-line comment), or a comment.
_SWIFT_TOKENS = re.compile(
    r'(?P<string>"(?:\\.|[^"\\\n])*")|(?P<tools>\A//\s*swift-tools-version[^\n]*)|(?P<comment>//[^\n]*|/\*.*?\*/)',
    re.DOTALL,
)


def _swift_code(path: str, text: str) -> str:
    """Package.swift without comments (keeping the tools version); Xcode files as written."""
    if PurePosixPath(path).name != PACKAGE_SWIFT:
        return text
    return _SWIFT_TOKENS.sub(lambda match: "" if match.lastgroup == "comment" else match[0], text)


SWIFT_BUILD_SETTINGS = requirement_reader(
    "Swift build settings",
    SWIFT_BUILD_SETTINGS_FILES,
    (*_SWIFT_WARNINGS, *_SWIFT_WARNINGS_AS_ERRORS),
    code=_swift_code,
)
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=SWIFT_ONLY,
    requirements=always(*_SWIFT_WARNINGS_AS_ERRORS),
    any_one=True,
    reads=(SWIFT_BUILD_SETTINGS.name,),
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration, Package.swift, the Xcode build settings or Bazel's copts",
        hint="build with -Xswiftc -warnings-as-errors (SwiftPM 6.2: treatAllWarnings(as: .error); Xcode: "
        "SWIFT_TREAT_WARNINGS_AS_ERRORS = YES)",
    ),
)

# Sanitizer builds: `swift test --sanitize=address`, or xcodebuild's scheme options.
SWIFT_SANITIZERS = (
    pattern("swift --sanitize=address", r"\bswift\s+(?:build|test|run)\b[^\n]*\s--sanitize[=\s]address\b"),
    pattern("swift --sanitize=thread", r"\bswift\s+(?:build|test|run)\b[^\n]*\s--sanitize[=\s]thread\b"),
    pattern("swift --sanitize=undefined", r"\bswift\s+(?:build|test|run)\b[^\n]*\s--sanitize[=\s]undefined\b"),
    pattern("-enableAddressSanitizer YES", r"-enableAddressSanitizer\s+YES\b"),
    pattern("-enableThreadSanitizer YES", r"-enableThreadSanitizer\s+YES\b"),
)
SANITIZERS = Practice(
    name=PracticeName.SANITIZERS,
    languages=SWIFT_ONLY,
    requirements=always(*(required(found, in_files=False) for found in SWIFT_SANITIZERS)),
    any_one=True,
    words=Wording(
        kind="sanitizers",
        hint="run swift test --sanitize=address (or thread) in CI (Xcode: -enableAddressSanitizer YES)",
        passed="sanitizers run in CI: {found}",
        failed="no sanitizer runs in CI; run swift test --sanitize=address",
        question="whether a sanitizer runs in CI",
    ),
)

# Compiling away Swift's bounds, overflow and exclusivity checks removes its built-in safety.
UNCHECKED = (
    pattern("-Ounchecked", r"-Ounchecked\b|\bSWIFT_OPTIMIZATION_LEVEL\s*=\s*\"?-Ounchecked"),
    pattern("unchecked exclusivity", r"-enforce-exclusivity=unchecked\b|\bSWIFT_ENFORCE_EXCLUSIVE_ACCESS\s*=\s*off\b"),
)


_UNCHECKED = tuple(required(option) for option in UNCHECKED)
SWIFT_HARDENING_SETTINGS = requirement_reader("Swift optimization settings", SWIFT_BUILD_SETTINGS_FILES, _UNCHECKED)
HARDENING = Practice(
    name=PracticeName.HARDENING,
    languages=SWIFT_ONLY,
    requirements=always(*_UNCHECKED),
    reads=(SWIFT_HARDENING_SETTINGS.name,),
    forbids=True,
    words=Wording(
        kind="Swift's runtime safety checks",
        hint="build releases with -O (the default), which keeps bounds, overflow and exclusivity checks",
        passed="release builds keep Swift's runtime safety checks (no -Ounchecked)",
        failed="Swift's runtime safety checks are compiled away",
    ),
)

SWIFTLINT_CONFIG = ".swiftlint.yml"
SWIFTLINT_SETTINGS = SettingsReader(
    name="SwiftLint", files=(SWIFTLINT_CONFIG,), read=lambda path, text: yaml_settings("SwiftLint", path, text)
)
_SWIFTLINT_PLUGIN = re.compile(r"\bSwiftLint(?:Build)?Plugin\b")
SWIFTLINT_PLUGIN = SettingsReader(
    name="SwiftLint plugin",
    files=(PACKAGE_SWIFT,),
    read=lambda path, text: matched_settings("SwiftPM", path, text, {"plugin": (_SWIFTLINT_PLUGIN, "SwiftLint")}),
)
# Commands that build a Swift package, and so run its build tool plugins.
_BUILDS = (("swift", "build"), ("swift", "test"), ("xcodebuild",))


def _swiftlint(command: Command, facts: Facts) -> Run | None:
    """`swiftlint` (or `swiftlint lint`), or a build running its build tool plugin. `--fix` corrects and fails on
    nothing: it counts only when its fixes fail the job or land in the change (docs/rules.md section 8, fix mode)."""
    argv = resolved(command)
    if starts_with(argv, ("swiftlint",)):
        fixing = has_option(argv, "--fix", "--autocorrect") or argv[1:2] == ("autocorrect",)
        return None if fixing and not changes_kept(command, facts).enforced else analysed()
    builds = starts_with(argv, *_BUILDS) is not None
    read = facts.where(Setting, tool="SwiftPM", key="plugin", value="SwiftLint")
    return analysed(read=read) if builds and read else None


def _every_default_rule_off(command: Command, facts: Facts) -> str:
    """Why SwiftLint checks nothing: `disabled_rules` names every default rule (policy/swiftlint_rules.toml) and
    none is re-enabled; else "" (upstream #477)."""
    table = policy_tables.load("swiftlint_rules")
    found = settings_read("SwiftLint", command, facts)
    every = set(table["default_rules"])
    off = next((setting for setting in found if setting.key == "disabled_rules" and every <= _names(setting)), None)
    enabling = (setting for setting in found if setting.key.split(".")[0] in table["enabling"])
    if off is None or any(setting.value != () for setting in enabling):
        return ""
    said = f"{BY_SETTINGS}turn every default rule off: {off.path} disabled_rules names all {len(every)} of them"
    return Detail.at(said, off.origin)


def _names(setting: Setting) -> set[str]:
    return {str(name) for name in setting.value} if isinstance(setting.value, tuple) else set()


SWIFTLINT_TOOL = analyzer(
    name="SwiftLint",
    languages=SWIFT_ONLY,
    how="swiftlint --strict (or the SwiftLint build tool plugin)",
    # `only_rules: []` runs no rule, nor `disabled_rules` naming every default rule (upstream #477).
    analyses=unless_off(unless_off(_swiftlint, setting_off("SwiftLint", "only_rules", ())), _every_default_rule_off),
    rules=defined_by(files=("SwiftLint",)),
    reads=("SwiftLint plugin",),
)
_BODY_LENGTH = "function_body_length"


def _body_length(facts: Facts, *, on: bool) -> list[Setting]:
    """SwiftLint settings turning function_body_length on (thresholds, `only_rules` with it) or off (disabled, or
    left out of `only_rules`)."""
    found = []
    for setting in facts.settings("SwiftLint"):
        names = setting.value if isinstance(setting.value, tuple) else ()
        if setting.key == "only_rules":
            found += [setting] if (_BODY_LENGTH in names) == on else []
        elif setting.key == "disabled_rules" and _BODY_LENGTH in names:
            found += [] if on else [setting]
        elif setting.key == _BODY_LENGTH or setting.key.startswith(f"{_BODY_LENGTH}."):
            found += [setting] if on else []
    return found


# function_body_length is on by default.
BODY_LENGTH = limiter(
    name="SwiftLint's function_body_length",
    languages=SWIFT_ONLY,
    how="swiftlint --strict",
    runs=_swiftlint,
    rule=Rule(
        describe=f"{_BODY_LENGTH} on in {SWIFTLINT_CONFIG}",
        enabled=lambda facts: _body_length(facts, on=True),
        disabled=lambda facts: _body_length(facts, on=False),
        default=True,
        # A single number is the warning limit and sets no error limit (like `[warning]`).
        unlimited=unlimited(
            "SwiftLint", dict.fromkeys((_BODY_LENGTH, f"{_BODY_LENGTH}.warning", f"{_BODY_LENGTH}.error"))
        ),
    ),
    reads=("SwiftLint plugin", "SwiftLint"),
)
FUNCTION_LENGTH_LIMITERS = (BODY_LENGTH, *function_length_limiters(SWIFT_ONLY))
SWIFTLINT_ACTION = Action(name="norio-nomura/action-swiftlint", runs=lambda _inputs: (("swiftlint",),))

# Swift has no audit tool of its own; osv-scanner audits what Package.resolved pins.
AUDITORS = multi_ecosystem_audits(SWIFT_ONLY)
# No Swift-specific security lints here: CodeQL, GitLab SAST or semgrep scan it.
SECURITY_SCANNERS = multi_language_scanners(SWIFT_ONLY)

PACKAGE_DEPENDENCY = re.compile(r"\.package\s*\(")
EXECUTABLE = re.compile(r"\.executable(?:Target)?\s*\(")


PACKAGE_SWIFT_DEPENDENCIES = manifest_reader(
    name="SwiftPM dependencies",
    manager="SwiftPM",
    files=(PACKAGE_SWIFT,),
    declares=lambda _path, text: bool(PACKAGE_DEPENDENCY.search(text)),
    application=lambda _path, text: bool(EXECUTABLE.search(text)),
)
# An Xcode project builds an app.
XCODE_APPLICATIONS = manifest_reader(
    name="Xcode applications",
    manager="SwiftPM",
    files=("project.pbxproj",),
    declares=lambda _path, _text: False,
    application=lambda path, _text: ".xcodeproj/" in path,
)
PACKAGE_RESOLVED = lockfile_reader(manager="SwiftPM", files=("Package.resolved",))
# An app (an Xcode project, or a package with an executable) pins its packages; a library's users resolve them.
SWIFTPM_PACKAGES = PackageManager(
    name="SwiftPM",
    languages=SWIFT_ONLY,
    lock=Lock.APPLICATIONS,
    applications_by_default=False,
    lock_hint="commit Package.resolved, so the application is built with the package versions it was tested with",
)

SWIFT_FUZZ_TARGETS = FuzzTargets(
    name='libFuzzer fuzz targets (@_cdecl("LLVMFuzzerTestOneInput"))',
    languages=SWIFT_ONLY,
    path=re.compile(r"\.swift$"),
    contains=re.compile(r"@_cdecl\(\"LLVMFuzzerTestOneInput\"\)"),
)
SWIFT_PROPERTY_TESTS = PropertyTests(
    name="SwiftCheck tests",
    languages=SWIFT_ONLY,
    path=re.compile(r"\.swift$"),
    contains=re.compile(r"SwiftCheck|\bproperty\(\""),
)


def _built_fuzzer(command: Command, _facts: Facts) -> Run | None:
    """A `.build/` product run with a libFuzzer option (`-max_total_time=30`); heuristic, as it is not known to be a
    fuzz target."""
    argv = resolved(command)
    if not argv or not argv[0].removeprefix("./").startswith(".build/"):
        return None
    return fuzzed(heuristic=True) if any(LIBFUZZER_OPTION.fullmatch(word) for word in argv[1:]) else None


SWIFT_LIBFUZZER = fuzzer(
    name="libFuzzer",
    languages=SWIFT_ONLY,
    how="a product built with -sanitize=fuzzer, run as .build/debug/<product> -max_total_time=30",
    runs=_built_fuzzer,
    targets=(SWIFT_FUZZ_TARGETS,),
)

SWIFT_TOOLCHAINS = versions_axis("Swift toolchain", SWIFT_LANGUAGE, SWIFT_ONLY, compiled=True)

_RELEASE = re.compile(r"(\d+(?:\.\d+)+)")


def _setup_swift(inputs: Mapping[str, str]) -> str | None:
    """compnerd/gha-setup-swift (Windows, upstream #207): the release its `tag` or `branch` names; none for a
    development branch. `swift-version` is read through the toolchain's `inputs`."""
    for key in ("tag", "branch"):
        if found := _RELEASE.search(inputs.get(key, "")):
            return found[1]
    return None


SWIFT = Ecosystem(
    label=SWIFT_LANGUAGE,
    links={SWIFT_LANGUAGE: "https://www.swift.org/"},
    languages=SWIFT_ONLY,
    build_systems=(SWIFTPM, XCODE, BAZEL),
    source_suffixes={".swift": SWIFT_LANGUAGE},
    toolchain=toolchain_patterns(
        SWIFT_LANGUAGE,
        inputs=("swift-version",),
        images=("swift",),
        more=(
            setting_pattern("xcode-version", r"(\d+(?:\.\d+)*|latest(?:-stable)?)"),
            r"\bXcode_(\d+(?:\.\d+)*)\.app\b",
        ),
        programs=(*subcommands("swift", "build", "test", "run", "package"), "xcodebuild"),
        setup=("swift",),
        steps=(("compnerd/gha-setup-swift", _setup_swift),),
    ),
)
