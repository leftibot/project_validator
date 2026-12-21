"""Ruby tools: test runners, coverage, formatters, analysers, scanners and auditors, and the settings they read."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import replace
from functools import partial
from pathlib import PurePosixPath

from project_validator.core import Context
from project_validator.ecosystems.ruby import RUBY_LANGUAGE, RUBY_ONLY, TEST_HELPERS
from project_validator.ecosystems.ruby.guards import Lookup, all_of, any_of, guarded, holds
from project_validator.facts import Command, Fact, Facts, Origin, Setting, resolved
from project_validator.facts.analysis import Strictness, analysed, analyzer, type_checked, type_checker
from project_validator.facts.arguments import has_option, positional, program, starts_with
from project_validator.facts.audit import audited, auditor
from project_validator.facts.coverage import Gates, Granularity, coverage_tool, gated_settings, reported
from project_validator.facts.expansion import CommandExpander, Expansion, Launched, joined, launcher, variable
from project_validator.facts.formatting import Enforcement, flagged, format_tool, formatted
from project_validator.facts.limits import Rule, limiter, unlimited
from project_validator.facts.security import scanned, scanner
from project_validator.facts.settings import SettingsReader, file_reader, matched_settings, settings, yaml_settings
from project_validator.facts.suppressions import Marker
from project_validator.facts.testing import TestFile, TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import (
    ANCHORED,
    CORRECTS,
    Claim,
    Run,
    Scoping,
    combined,
    defined_by,
    either,
    starts,
    when,
)
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners
from project_validator.tools.shell_scripts import interpreter

RAKEFILES = ("Rakefile", "rakefile", "Rakefile.rb")


RUBOCOP_CONFIG = ".rubocop.yml"


_RUBOCOP_TASK = re.compile(r"\bRuboCop::RakeTask\.new(?:\s*\(?\s*:(\w+))?")


_STANDARD_TASK = re.compile(r"\bStandard::RakeTask\b|\bstandard/rake\b")


_DEFAULT_TASK = re.compile(r"\btask\s*\(?\s*:?default\s*(?:=>|:)\s*((?:%[iwIW])?\[[^\]]*\]|:\w+|[\"']\w+[\"'])")


# RSpec::Core::RakeTask.new(:spec), Rake::TestTask.new(:test), Minitest::TestTask.create: their name, if given.
_TEST_TASK = re.compile(
    r"\b(RSpec::Core::RakeTask|Rake::TestTask|Minitest::TestTask)\.(?:new|create)(?:\s*\(?\s*:(\w+))?"
)


def _read_rake_tasks(path: str, text: str) -> Iterator[Setting]:
    """The RuboCop, Standard and test tasks a Rakefile defines, and its default task's prerequisites (regex)."""
    rubocop = (match[1] or "rubocop" for match in _RUBOCOP_TASK.finditer(text))
    standard = ("standard" for _ in _STANDARD_TASK.finditer(text))
    tests = (match[2] or ("spec" if match[1].startswith("RSpec") else "test") for match in _TEST_TASK.finditer(text))
    defaults = (re.findall(r"\w+", match[1]) for match in _DEFAULT_TASK.finditer(text))
    found = [*(("task.RuboCop", name) for name in rubocop), *(("task.Standard", name) for name in standard)]
    found += [("task.tests", name) for name in tests]
    found += [("default", tuple(names)) for names in defaults]
    yield from settings("Rake", path, found, heuristic=True)


RAKE_TASKS = SettingsReader(name="Rake", files=(*RAKEFILES, "*.rake"), read=_read_rake_tasks)


def _rake_tasks(command: Command, facts: Facts, tool: str) -> list[Setting]:
    """The Rakefile's `tool` tasks that `rake` runs: those named, or the default task's."""
    argv = resolved(command)
    if program(argv) != "rake":
        return []
    targets = set(positional(argv)[0]) or {"default"}
    if "default" in targets:
        defaults = (found.value for found in facts.where(Setting, tool="Rake", key="default"))
        targets |= {str(name) for names in defaults if isinstance(names, tuple) for name in names}
    return [task for task in facts.where(Setting, tool="Rake", key=f"task.{tool}") if task.value in targets]


def _rake_task(tool: str) -> Claim:
    """`rake <task>`, or `rake` with that default, running the Rakefile's task for `tool`."""

    def formats(command: Command, facts: Facts) -> Run | None:
        read = _rake_tasks(command, facts, tool)
        return formatted(command, facts, checks=True, read=read) if read else None

    return formats


def _lints(program_name: str, autocorrects: frozenset[str], tool: str) -> Claim:
    """A linter run, or the Rake task that runs it; one that corrects what it can is weaker (it warns)."""

    def analyses(command: Command, facts: Facts) -> Run | None:
        argv = resolved(command)
        if starts_with(argv, (program_name,)):
            return analysed(advisory=CORRECTS if has_option(argv, *autocorrects) else "")
        read = _rake_tasks(command, facts, tool)
        return analysed(read=read) if read else None

    return analyses


RUBOCOP_SETTINGS = SettingsReader(
    name="RuboCop", files=(RUBOCOP_CONFIG,), read=lambda path, text: yaml_settings("RuboCop", path, text)
)


STANDARD_FILES = file_reader("Standard", (".standard.yml",))


SYNTAX_TREE_FILES = file_reader("syntax_tree", (".streerc",))


# RuboCop, Standard and syntax_tree all work without configuration. Options that correct rather than report:
_RUBOCOP_CORRECTS = frozenset({"-a", "-A", "--autocorrect", "--autocorrect-all", "-x", "--fix-layout"})


_STANDARD_CORRECTS = frozenset({"--fix", "--fix-unsafely"})


RUBOCOP = combined(
    format_tool(
        name="RuboCop",
        languages=RUBY_ONLY,
        can={Enforcement.CHECK: "rubocop", Enforcement.APPLY: "rubocop -a"},
        formats=either(flagged(("rubocop",), applies=_RUBOCOP_CORRECTS), _rake_task("RuboCop")),
        style=defined_by(files=("RuboCop",)),
        reads=("Rake",),
    ),
    analyzer(
        name="RuboCop",
        languages=RUBY_ONLY,
        how="rubocop",
        analyses=_lints("rubocop", _RUBOCOP_CORRECTS, "RuboCop"),
        rules=defined_by(files=("RuboCop",)),
        reads=("Rake",),
    ),
)


STANDARD = combined(
    format_tool(
        name="Standard",
        languages=RUBY_ONLY,
        can={Enforcement.CHECK: "standardrb", Enforcement.APPLY: "standardrb --fix"},
        formats=either(flagged(("standardrb",), applies=_STANDARD_CORRECTS), _rake_task("Standard")),
        style=defined_by(files=("Standard",)),
        reads=("Rake",),
    ),
    analyzer(
        name="Standard",
        languages=RUBY_ONLY,
        how="standardrb",
        analyses=_lints("standardrb", _STANDARD_CORRECTS, "Standard"),
        rules=defined_by(files=("Standard",)),
        reads=("Rake",),
    ),
)


SYNTAX_TREE = format_tool(
    name="syntax_tree",
    languages=RUBY_ONLY,
    can={Enforcement.CHECK: "stree check", Enforcement.APPLY: "stree write"},
    formats=flagged(("stree", "check"), ("stree", "write"), checks=("check",)),
    style=defined_by(files=("syntax_tree",)),
)


# RSpec specs, and Minitest (or test-unit) tests.
RUBY_TEST_FILES = TestFiles(
    name="spec/**/*_spec.rb or test/**/*_test.rb files",
    languages=RUBY_ONLY,
    path=re.compile(r"(?:^|/)spec/(?:.+/)?[^/]+_spec\.rb$|(?:^|/)test/(?:.+/)?(?:[^/]+_test|test_[^/]+)\.rb$"),
)


_RUBY_RUNNERS = frozenset({"rspec", "m", "turbo_tests", "parallel_rspec"})


# A project's own runner (`test/runner`): a suffixless Ruby script that loads a test framework.
_RUNNER_SCRIPT = "test runner script"
_LOADS_TESTS = re.compile(r"""^\s*require\s*\(?\s*["'](?:minitest/autorun|test/unit|rspec/autorun)["']""", re.MULTILINE)


def _runner_scripts(context: Context) -> Iterator[Setting]:
    project = context.project
    for path in project.files():
        ruby = not PurePosixPath(path).suffix and interpreter(project.read_head(path, 160)) == "ruby"
        if ruby and _LOADS_TESTS.search(project.read_text(path)):
            yield from settings("Ruby", path, ((_RUNNER_SCRIPT, path),))


RUNNER_SCRIPTS = SettingsReader(name="Ruby test runner scripts", files=(), read_project=_runner_scripts)


def _rails_tests(argv: tuple[str, ...]) -> bool:
    """`rails test` or a `test:*` task except `test:prepare`, also via `bin/rails` (upstream #482)."""
    task = argv[1] if program(argv) == "rails" and len(argv) > 1 else ""
    return (task == "test" or task.startswith("test:")) and task != "test:prepare"


def _ruby_tests(command: Command, facts: Facts) -> Run | None:
    """rspec and similar, `rails test`, ruby running tests (`ruby -Itest`, a test file), `rake test`/`spec` or a
    Rakefile test task, or the project's runner script."""
    argv = resolved(command)
    name = program(argv)
    ruby_runs_tests = name == "ruby" and ("-Itest" in argv or any(RUBY_TEST_FILES.path.search(word) for word in argv))
    if name in _RUBY_RUNNERS or _rails_tests(argv) or ruby_runs_tests:
        return tested()
    script = joined(command.directory, argv[0]) if argv else ""
    if runner := [found for found in facts.where(Setting, tool="Ruby", key=_RUNNER_SCRIPT) if found.value == script]:
        return tested(read=runner)
    if read := _rake_tasks(command, facts, "tests"):
        return tested(read=read)
    return tested(heuristic=True) if name == "rake" and {"test", "spec"} & set(argv[1:]) else None


RUBY_TESTS = test_runner(
    name="rspec, rake test or rails test",
    languages=RUBY_ONLY,
    how="rspec, rake test or rails test",
    runs=_ruby_tests,
    tests=tests_of(RUBY_TEST_FILES.name),
    reads=("Rake",),
)

# Cucumber features: Gherkin files under `features/`, implemented by Ruby step definitions.
CUCUMBER_FEATURES = "Cucumber features (features/**/*.feature)"
_GHERKIN = re.compile(r"^\s*(?:Feature|Scenario(?: Outline)?):", re.MULTILINE)


def _read_feature(path: str, text: str) -> Iterator[Fact]:
    if "features" in PurePosixPath(path).parts[:-1] and _GHERKIN.search(text):
        yield TestFile(origin=Origin(path=path), language=RUBY_LANGUAGE, kind=CUCUMBER_FEATURES)


CUCUMBER_FEATURE_FILES = SettingsReader(name="Cucumber features", files=("*.feature",), read=_read_feature)
CUCUMBER = test_runner(
    name="cucumber",
    languages=RUBY_ONLY,
    how="cucumber",
    runs=when(starts(("cucumber",)), tested),
    tests=tests_of(CUCUMBER_FEATURES),
)


# Commands that run Ruby tests, and so the helpers that start SimpleCov.
_TEST_RUNNERS = frozenset({"rspec", "rake", "rails", "ruby", "cucumber", "parallel_rspec", "turbo_tests", "m"})


SIMPLECOV_STARTED = re.compile(r"\bSimpleCov\.start\b")


SIMPLECOV_BRANCHES = re.compile(r"\b(?:enable|primary)_coverage\s*\(?\s*:branch\b")


# Requiring SimpleCov loads .simplecov; .rspec may require it for every run.
SIMPLECOV_REQUIRED = re.compile(
    r"""\brequire\s*\(?\s*["']simplecov["']|^\s*(?:--require|-r)[\s=]*simplecov\s*$""", re.M
)
_SIMPLECOV_CONFIG = ".simplecov"
# SimpleCov's minimums (#884): `minimum_coverage 90` (lines), or per criterion (`line: 90, branch: 80`); also by file.
_MINIMUM_NAME = re.compile(r"\bminimum_coverage(?:_by_file)?\b")
# Its arguments, up to a modifier (`if`, `unless`) guarding it.
_MINIMUM = re.compile(r"\b(minimum_coverage(?:_by_file)?)\b[ \t(]*((?:(?!\b(?:if|unless)\b)[^\n#)])*)")
_CRITERION = re.compile(r":?\b(line|branch)\b\s*(?::|=>)\s*([^,}\n]+?)\s*(?=[,}]|$)")
_CRITERIA = {"line": Granularity.LINE, "branch": Granularity.BRANCH}


def _minimums(text: str) -> Iterator[tuple[str, object]]:
    """Each minimum SimpleCov fails below, as (`minimum_coverage.<criterion>`, value)."""
    for name, arguments in _MINIMUM.findall(text):
        # A plain value is for lines; a computed one (`ENV["MIN"].to_f`) is kept as written (#812).
        found = _CRITERION.findall(arguments) or ([("line", arguments.strip())] if arguments.strip() else [])
        yield from ((f"{name}.{criterion}", value) for criterion, value in found)


def _read_simplecov_settings(path: str, text: str) -> Iterator[Setting]:
    """Whether a file requires SimpleCov, whether a test helper (or .simplecov) starts it, and whether it counts
    branches (regex); each with the environment guard it is behind, if any (`<key>.when`)."""
    found: list[tuple[str, object]] = []
    for key, pattern, value in (
        ("require", SIMPLECOV_REQUIRED, True),
        ("start", SIMPLECOV_STARTED, True),
        ("enable_coverage", SIMPLECOV_BRANCHES, "branch"),
    ):
        guard = guarded(text, pattern) if PurePosixPath(path).name != ".rspec" or key == "require" else None
        if key == "start" and guard is None and PurePosixPath(path).name == _SIMPLECOV_CONFIG:
            guard = ""  # .simplecov is SimpleCov's own configuration, loaded when it is required
        found += [(key, value), *([(f"{key}.when", guard)] if guard else [])] if guard is not None else []
    if (minimums := list(_minimums(text))) and (guard := guarded(text, _MINIMUM_NAME)) is not None:
        found += [("minimum_coverage.when", guard), *minimums]
    yield from settings("SimpleCov", path, found, heuristic=True)


SIMPLECOV_SETTINGS = SettingsReader(
    name="SimpleCov",
    files=(*(PurePosixPath(path).name for path in TEST_HELPERS), ".rspec", *RAKEFILES, "*.rake"),
    read=_read_simplecov_settings,
)


def _condition(read: Iterable[Setting], key: str) -> dict[str, str]:
    """Each file doing `key` (`start`), with the condition it does it under ("" for always)."""
    read = tuple(read)
    guards = {setting.path: str(setting.value) for setting in read if setting.key == f"{key}.when"}
    return {setting.path: guards.get(setting.path, "") for setting in read if setting.key == key}


def _start_condition(facts: Facts, read: tuple[Setting, ...]) -> str | None:
    """The condition SimpleCov starts under, None if nothing starts it. .simplecov starts it once required; if
    nothing seen requires it, something unseen does (`RUBYOPT=-rsimplecov`)."""
    starts = _condition(read, "start")
    if not starts:
        return None
    requires = _condition(facts.settings("SimpleCov"), "require")
    required = any_of(requires.values()) if requires else ""
    return any_of(
        all_of((guard, required)) if PurePosixPath(path).name == _SIMPLECOV_CONFIG else guard
        for path, guard in starts.items()
    )


def _simplecov(command: Command, facts: Facts) -> Run | None:
    """SimpleCov, started by .simplecov or a test helper when CI runs tests; lines, plus branches if enabled. A
    start or setting behind an environment guard counts only where the command's environment meets it (#589)."""
    argv = resolved(command)
    if program(argv) not in _TEST_RUNNERS or (program(argv) == "rails" and argv[1:2] != ("test",)):
        return None
    read = facts.settings("SimpleCov", paths=[joined(command.directory, path) for path in TEST_HELPERS])
    lookup = partial(variable, command, facts=facts)
    if (start := _start_condition(facts, read)) is None or (started := holds(start, lookup)) is False:
        return None
    if started is None:
        return Run(provides={}, unsettled=f"SimpleCov starts only if {start}, which its environment does not settle")
    enabling = _condition(read, "enable_coverage")
    branches = any_of(enabling.values())
    branch = holds(branches, lookup) if enabling else False
    (gated, ungated, unread), unsettled = _simplecov_gates(read, lookup, counts_branches=branch is True)
    branch_found = Granularity.BRANCH if branch else None
    run = reported(Granularity.LINE, branch_found, gated=gated, read=read, ungated=ungated, unread=unread)
    if branch is None:
        unsettled.append(f"SimpleCov counts branches only if {branches}, which its environment does not settle")
    return replace(run, unsettled="; ".join(filter(None, [run.unsettled, *unsettled])))


def _simplecov_gates(read: tuple[Setting, ...], lookup: Lookup, *, counts_branches: bool) -> tuple[Gates, list[str]]:
    """What SimpleCov's minimums gate where its environment meets their guard (see `gated_on`), and what the
    environment leaves unsettled. A branch minimum gates only the branches counted."""
    criteria = {"line", "branch"} if counts_branches else {"line"}
    given = [(_CRITERIA[name], setting) for setting in read if (name := setting.key.split(".")[-1]) in criteria]
    # Each file with a minimum says what guards it ("" for nothing).
    guards = {setting.path: str(setting.value) for setting in read if setting.key == "minimum_coverage.when"}
    guard = any_of(dict.fromkeys(guards[setting.path] for _, setting in given))
    applies = holds(guard, lookup)
    why = f"SimpleCov's minimum coverage applies only if {guard}, which its environment does not settle"
    return gated_settings(found for found in given if applies), [why] if applies is None else []


SIMPLECOV = coverage_tool(
    name="SimpleCov",
    languages=RUBY_ONLY,
    can={Granularity.LINE: "SimpleCov", Granularity.BRANCH: "SimpleCov enable_coverage :branch"},
    measures=_simplecov,
    reads=("SimpleCov",),
    gates={
        Granularity.LINE: "SimpleCov minimum_coverage 90",
        Granularity.BRANCH: "SimpleCov minimum_coverage branch: 80, with enable_coverage :branch",
    },
)


BUNDLE_EXEC = launcher("bundle exec", (("bundle", "exec"), ("bundler", "exec")))
_RUBY_OPTIONS_WITH_VALUES = frozenset({"-I", "-r", "-E", "-C", "-x", "-0", "-F", "--encoding"})


def _ruby_s(command: Command, _: Context) -> list[Expansion] | None:
    """`ruby -S bundle exec cucumber`: ruby runs a script from the PATH, after its own options."""
    argv = resolved(command)
    if program(argv) not in ("ruby", "jruby") or "-S" not in argv:
        return None
    words = iter(argv[1:])
    for word in words:
        if word == "-S":
            launched = tuple(words)
            return [Launched(argv=launched)] if launched else []
        if word in _RUBY_OPTIONS_WITH_VALUES:
            next(words, None)
        elif not word.startswith("-"):
            return None  # a script ruby runs, whose arguments `-S` is one of
    return None


RUBY_S = CommandExpander(name="ruby -S", expand=_ruby_s)


AUDITORS = (
    auditor(
        name="bundler-audit",
        languages=RUBY_ONLY,
        how="bundle audit check --update",
        audits=when(starts(("bundler-audit",), ("bundle-audit",), ("bundle", "audit")), audited),
    ),
    *multi_ecosystem_audits(RUBY_ONLY),
)


def _rubocop_security(command: Command, facts: Facts) -> Run | None:
    """RuboCop linting, whose Security cops are on by default."""
    linted = _lints("rubocop", _RUBOCOP_CORRECTS, "RuboCop")(command, facts)
    return None if linted is None else scanned(read=linted.read, advisory=linted.advisory)


SECURITY_SCANNERS = (
    scanner(name="brakeman", languages=RUBY_ONLY, how="brakeman", scans=when(starts(("brakeman",)), scanned)),
    scanner(name="RuboCop Security cops", languages=RUBY_ONLY, how="rubocop", scans=_rubocop_security, reads=("Rake",)),
    *multi_language_scanners(RUBY_ONLY),
)


_METHOD_LENGTH = "Metrics/MethodLength"


def _method_length(facts: Facts, *, on: bool) -> list[Setting]:
    """RuboCop settings that turn Metrics/MethodLength on (Max, or enabled) or off (it, or all Metrics, disabled)."""
    if on:
        keys = {f"{_METHOD_LENGTH}.Max": None, f"{_METHOD_LENGTH}.Enabled": True}
    else:
        keys = {f"{_METHOD_LENGTH}.Enabled": False, "Metrics.Enabled": False}
    return [
        setting
        for setting in facts.settings("RuboCop")
        if setting.key in keys and keys[setting.key] in (None, setting.value)
    ]


# Metrics/MethodLength is on by default; Standard turns the Metrics cops off.
METHOD_LENGTH = limiter(
    name="RuboCop's Metrics/MethodLength",
    languages=RUBY_ONLY,
    how="rubocop",
    runs=_lints("rubocop", _RUBOCOP_CORRECTS, "RuboCop"),
    rule=Rule(
        describe=f"{_METHOD_LENGTH} on in {RUBOCOP_CONFIG}",
        enabled=lambda facts: _method_length(facts, on=True),
        disabled=lambda facts: _method_length(facts, on=False),
        default=True,
        unlimited=unlimited("RuboCop", {f"{_METHOD_LENGTH}.Max": None}),
    ),
    reads=("Rake", "RuboCop"),
)


FUNCTION_LENGTH_LIMITERS = (METHOD_LENGTH, *function_length_limiters(RUBY_ONLY))
# `AllCops: Exclude:` exempts matching files (relative to the configuration's folder) from every cop.
RUBOCOP_SCOPE = Scoping(
    tools=("RuboCop", METHOD_LENGTH.name, "RuboCop Security cops"),
    settings="RuboCop",
    excludes=("AllCops.Exclude",),
    how=ANCHORED,
)


REEK_FILES = file_reader("Reek", (".reek.yml",))


REEK = analyzer(
    name="Reek",
    languages=RUBY_ONLY,
    how="reek",
    analyses=lambda command, _facts: analysed() if program(resolved(command)) == "reek" else None,
    rules=defined_by(files=("Reek",)),
)


SORBET_STRICT = re.compile(r"^#\s*typed:\s*(?:strict|strong)\b", re.MULTILINE)


STEEP_STRICT = re.compile(r"\bD::Ruby\.strict\b")


def _read_sigils(path: str, text: str) -> Iterator[Setting]:
    """Sorbet's strictness sigil, in the first lines of a Ruby file (`# typed: strict`)."""
    return matched_settings("Sorbet", path, text[:512], {"strict": (SORBET_STRICT, True)})


SORBET_SIGILS = SettingsReader(name="Sorbet", files=("*.rb", "*.rbi"), read=_read_sigils)


SORBET_FILES = file_reader("Sorbet configuration", ("sorbet/config",))


STEEPFILE = SettingsReader(
    name="Steep",
    files=("Steepfile",),
    read=lambda path, text: matched_settings("Steep", path, text, {"strict": (STEEP_STRICT, True)}),
)


def _type_checks(prefix: tuple[str, ...], tool: str) -> Claim:
    def checks(command: Command, facts: Facts) -> Run | None:
        if resolved(command)[: len(prefix)] != prefix:
            return None
        strict = facts.where(Setting, tool=tool, key="strict")[:1]
        return type_checked(strict=bool(strict), read=strict)

    return checks


SORBET = type_checker(
    name="Sorbet",
    languages=RUBY_ONLY,
    can={Strictness.CHECKS: "srb tc (Sorbet)", Strictness.STRICT: "# typed: strict files (Sorbet)"},
    checks=_type_checks(("srb", "tc"), "Sorbet"),
    configuration=defined_by(files=("Sorbet configuration",)),
    reads=("Sorbet",),
)


STEEP = type_checker(
    name="Steep",
    languages=RUBY_ONLY,
    can={
        Strictness.CHECKS: "steep check (Steep, with RBS signatures)",
        Strictness.STRICT: "D::Ruby.strict in the Steepfile",
    },
    checks=_type_checks(("steep", "check"), "Steep"),
    configuration=defined_by(files=("Steep",)),
    reads=("Steep",),
)

RUBOCOP_DISABLE = Marker(
    tool="RuboCop",
    languages=RUBY_ONLY,
    pattern=re.compile(r"#\s*rubocop:(?:disable|todo)\s+(?P<codes>[\w/]+(?:\s*,\s*[\w/]+)*)(?P<reason>[^\n]*)"),
)
