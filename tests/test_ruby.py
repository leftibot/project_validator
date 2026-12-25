"""The Ruby profile's rules, judged by the generic checks in the Bundler project layout."""

from __future__ import annotations

import json
import re
import unittest

from project_validator.core import Result, Status
from project_validator.ecosystems.ruby import BUNDLE, BUNDLER_PACKAGES, RUBY
from project_validator.ecosystems.ruby.guards import guarded, holds
from project_validator.ecosystems.ruby.tools import CUCUMBER, RUBY_TESTS, _read_simplecov_settings
from project_validator.facts import Facts, Unknown
from project_validator.facts.expansion import UNSETTLED
from project_validator.facts.tools import ToolRun
from tests.support import (
    GITHUB_WORKFLOW,
    checks_named,
    ci,
    ci_running,
    project_facts,
    run_as,
    run_in_layout,
)
from tests.support import command as shell_command

(
    CODE_FORMATTING,
    COMPILER_WARNINGS,
    COVERAGE,
    DEPENDENCY_AUDIT,
    DEPENDENCY_MANAGEMENT,
    FUNCTION_LIMITS,
    LICENSE,
    PLATFORM_MATRIX,
    SECURITY_SCANNING,
    STATIC_ANALYSIS,
    TESTS_RUN,
    TYPE_CHECKING_CHECK,
) = checks_named(
    "code-formatting",
    "compiler-warnings",
    "coverage",
    "dependency-audit",
    "dependency-management",
    "function-limits",
    "license",
    "platform-matrix",
    "security-scanning",
    "static-analysis",
    "tests-run",
    "type-checking",
)
RAKEFILE = {
    "Rakefile": 'require "rubocop/rake_task"\nRSpec::Core::RakeTask.new(:spec)\nRuboCop::RakeTask.new\n'
    "task default: %i[spec rubocop]\n"
}
GEMS = {"Gemfile": 'source "https://rubygems.org"\ngem "rack"\n'}
SPEC = {"spec/app_spec.rb": 'RSpec.describe App do\n  it("adds") { expect(1 + 2).to eq(3) }\nend\n'}

TYPE_HINT = "consider running a type checker in CI: srb tc (Sorbet) or steep check (Steep, with RBS signatures)"
STRICT_HINT = "consider enabling strict mode: # typed: strict files (Sorbet) or D::Ruby.strict in the Steepfile"


def _simplecov_measures(files: dict[str, str]) -> tuple[str, ...]:
    """The granularities SimpleCov's runs measure in a project of `files`, finest last."""
    runs = (run for run in project_facts(files).of(ToolRun) if run.tool == "SimpleCov")
    found = {level for run in runs for level in run.provides.get("coverage", ())}
    return tuple(level for level in ("line", "branch") if level in found)


class RakeTests(unittest.TestCase):
    def test_the_rakefile_counts_when_ci_runs_rake(self) -> None:
        files = {**RAKEFILE, **SPEC, **ci("bundle exec rake")}
        self.assertEqual(
            run_as(self, TESTS_RUN, files, RUBY),
            Result.passed(
                "spec/**/*_spec.rb or test/**/*_test.rb files: 1 file, run by rspec, rake test or rails test"
            ),
        )
        self.assertEqual(run_as(self, CODE_FORMATTING, files, RUBY), Result.passed("CI enforces the RuboCop style"))
        # Without rake in CI, the Rakefile runs nothing.
        self.assertEqual(
            run_as(self, TESTS_RUN, {**RAKEFILE, **SPEC, **ci("bundle install")}, RUBY).status, Status.FAIL
        )

    def test_ruby_s_runs_the_program_it_names(self) -> None:
        """`ruby -S bundle exec cucumber` runs the `bundle` script on the PATH, which runs cucumber (#257)."""
        files = {"features/site.feature": "Feature: site\n", **ci("time ruby -S bundle exec cucumber --color")}
        self.assertEqual(run_as(self, TESTS_RUN, files, RUBY).status, Status.PASS)
        files = {**SPEC, **ci("jruby -w -I lib -S rspec spec")}
        self.assertEqual(run_as(self, TESTS_RUN, files, RUBY).status, Status.PASS)

    def test_tasks_in_rakelib_count_too(self) -> None:
        files = {"rakelib/lint.rake": "require 'standard/rake'\n", **ci("rake standard")}
        self.assertEqual(run_as(self, CODE_FORMATTING, files, RUBY).status, Status.PASS)

    def test_autocorrecting_enforces_nothing(self) -> None:
        for command in ("rubocop -A", "standardrb --fix"):
            with self.subTest(command=command):
                self.assertEqual(run_as(self, CODE_FORMATTING, ci(command), RUBY).status, Status.FAIL)
        self.assertEqual(
            run_as(self, CODE_FORMATTING, ci("bundle exec stree check lib/**/*.rb"), RUBY).status, Status.PASS
        )

    def test_tests_are_specs_or_minitest_files(self) -> None:
        for path in ("spec/models/user_spec.rb", "test/app_test.rb", "test/unit/test_app.rb"):
            with self.subTest(path=path):
                self.assertEqual(run_as(self, TESTS_RUN, {path: "", **ci("rails test")}, RUBY).status, Status.PASS)
        self.assertEqual(run_as(self, TESTS_RUN, {"lib/app_spec.rb": ""}, RUBY).status, Status.FAIL)


class SettingTests(unittest.TestCase):
    def test_simplecov_must_count_branches(self) -> None:
        branch = {".simplecov": "SimpleCov.start do\n  enable_coverage(:branch)\nend\n"}
        # The folder a run of the tests names must be there for it to run any (upstream #575).
        specs = {"spec/models/user_spec.rb": "describe 'user' do\nend\n"}
        for command in ("bundle exec rake", "bin/rails test", "bundle exec rspec spec/models"):
            with self.subTest(command=command):
                result = run_as(self, COVERAGE, {**branch, **specs, **ci(command)}, RUBY)
                measured = "branch coverage is reported with SimpleCov, but no threshold fails CI when it falls"
                self.assertEqual((result.status, result.message), (Status.FAIL, measured))
        # SimpleCov starts when the tests run, and counts lines unless told to count branches too.
        lines = {"spec/spec_helper.rb": 'require "simplecov"\nSimpleCov.start\n', **ci("bundle exec rspec")}
        for files in (branch, {**branch, **ci("bundle exec rubocop")}, lines):
            with self.subTest(files=files):
                self.assertEqual(run_as(self, COVERAGE, files, RUBY).status, Status.FAIL)

    def test_simplecov_s_minimum_coverage_gates_it(self) -> None:
        """`minimum_coverage` (#884), per criterion or for lines, overall or by file; a branch minimum gates only the
        branches SimpleCov counts, and one behind a guard only where CI meets it."""
        start = "SimpleCov.start do\n  enable_coverage :branch\n  %s\nend\n"
        cases = {
            "lines": (start % "minimum_coverage 90", "", Status.WARN),
            "branches": (start % "minimum_coverage line: 90, branch: 80", "", Status.PASS),
            "by file, as a hash": (start % "minimum_coverage_by_file({ :branch => 70 })", "", Status.PASS),
            "lines, branches not counted": ("SimpleCov.start do\n  minimum_coverage 90\nend\n", "", Status.WARN),
            "branches not counted": ("SimpleCov.start do\n  minimum_coverage branch: 80\nend\n", "", Status.FAIL),
            "at 0": (start % "minimum_coverage branch: 0", "", Status.FAIL),
            "guarded, met": (start % "minimum_coverage branch: 80 if ENV['STRICT']", "STRICT=1 ", Status.PASS),
            "lines, guarded": (start % "minimum_coverage 90 unless ENV['LAX']", "", Status.WARN),
            "guarded, not met": (start % "minimum_coverage branch: 80 if ENV['STRICT']", "", Status.FAIL),
            "a comment": (start % "# minimum_coverage branch: 80", "", Status.FAIL),
            "computed": (start % 'minimum_coverage branch: ENV["MIN"].to_f', "", Status.UNKNOWN),
            "no value": (start % "minimum_coverage", "", Status.FAIL),
        }
        for case, (helper, environment, status) in cases.items():
            with self.subTest(case=case):
                files = {"spec/spec_helper.rb": helper, "spec/app_spec.rb": "", **ci(f"{environment}bundle exec rspec")}
                self.assertEqual(run_as(self, COVERAGE, files, RUBY).status, status)
        low = {"spec/spec_helper.rb": start % "minimum_coverage branch: 0", "spec/app_spec.rb": "", **ci("rspec")}
        note = "SimpleCov's threshold fails no run (minimum_coverage.branch: 0): in place but not enforced"
        self.assertEqual(run_as(self, COVERAGE, low, RUBY).details[-1], note)

    def test_simplecov_runs_with_the_tests_where_they_find_its_helper(self) -> None:
        """`rails test` (with or without paths) runs the tests, `rails server` does not; the helper is the one where
        the tests run."""
        helper = "require 'simplecov'\nSimpleCov.start\n"
        for line, files, measured in (
            ("bin/rails test", {"test/test_helper.rb": helper}, ("line",)),
            ("bin/rails test test/models", {"test/test_helper.rb": helper}, ("line",)),
            ("rails server", {"test/test_helper.rb": helper}, ()),
            ("rspec", {"sub/spec/spec_helper.rb": helper}, ()),
            ("cd sub && rspec", {"sub/spec/spec_helper.rb": helper}, ("line",)),
        ):
            with self.subTest(line=line):
                self.assertEqual(_simplecov_measures({**files, **ci(line)}), measured)

    def test_simplecov_s_reader_reads_only_the_require_in_rspec_options(self) -> None:
        text = "--require simplecov\nSimpleCov.start do\n  enable_coverage :branch\nend\n"
        keyed = {path: {s.key: s.value for s in _read_simplecov_settings(path, text)} for path in (".rspec", "x.rb")}
        self.assertEqual(keyed[".rspec"], {"require": True})
        self.assertEqual(keyed["x.rb"], {"require": True, "start": True, "enable_coverage": "branch"})

    def test_simplecov_behind_an_environment_guard_starts_only_where_ci_sets_it(self) -> None:
        """sinatra starts SimpleCov only `if ENV['COVERAGE']`, which no CI job sets: no coverage is measured (#589)."""
        sinatra = (
            "if ENV['COVERAGE']\n  require 'simplecov'\n  SimpleCov.start do\n    enable_coverage :branch\n  end\nend\n"
        )
        for helper, command, measured in (
            (sinatra, "bundle exec rake test", ()),
            (sinatra, "COVERAGE=1 bundle exec rake test", ("line", "branch")),
            (sinatra, "export COVERAGE=true && bundle exec rake test", ("line", "branch")),
            ("SimpleCov.start if ENV.fetch('COVERAGE', false)\n", "bundle exec rake test", ()),
            ("ENV['COVERAGE'] == 'true' && SimpleCov.start\n", "COVERAGE=false bundle exec rake test", ()),
            ("return unless ENV['COVERAGE']\nSimpleCov.start\n", "COVERAGE=1 bundle exec rake test", ("line",)),
            ("unless ENV['NO_COVERAGE']\n  SimpleCov.start\nend\n", "bundle exec rake test", ("line",)),
            ("unless ENV['NO_COVERAGE']\n  SimpleCov.start\nend\n", "NO_COVERAGE=1 bundle exec rake test", ()),
            # GitHub's runner sets CI; a test that reads no variable is no guard.
            ("SimpleCov.start if ENV['CI']\n", "bundle exec rake test", ("line",)),
            ("if RUBY_ENGINE == 'ruby'\n  SimpleCov.start\nend\n", "bundle exec rake test", ("line",)),
        ):
            with self.subTest(helper=helper, command=command):
                files = {"test/test_helper.rb": helper, "test/app_test.rb": "", **ci(command)}
                self.assertEqual(_simplecov_measures(files), measured)

    def test_simplecov_configuration_starts_only_where_ci_requires_simplecov(self) -> None:
        """rubocop's .simplecov starts SimpleCov, but only its Rakefile requires it, `if ENV['COVERAGE']` (#589)."""
        simplecov = {".simplecov": "SimpleCov.start do\n  enable_coverage :branch\nend\n", "spec/app_spec.rb": ""}
        rakefile = {"Rakefile": "require 'simplecov' if ENV['COVERAGE']\nRSpec::Core::RakeTask.new(:spec)\n"}
        for files, command, measured in (
            (rakefile, "bundle exec rake spec", ()),
            (rakefile, "COVERAGE=1 bundle exec rake spec", ("line", "branch")),
            ({**rakefile, ".rspec": "--require simplecov\n"}, "bundle exec rake spec", ("line", "branch")),
            # Required by nothing seen: by something unseen (RUBYOPT).
            ({}, "bundle exec rspec", ("line", "branch")),
        ):
            with self.subTest(files=files, command=command):
                self.assertEqual(_simplecov_measures({**simplecov, **files, **ci(command)}), measured)

    def test_simplecov_branches_behind_a_guard_count_only_where_ci_sets_it(self) -> None:
        helper = "SimpleCov.start do\n  enable_coverage :branch if ENV['BRANCHES'] == 'true'\nend\n"
        for command, measured in (
            ("bundle exec rspec", ("line",)),
            ("BRANCHES=false bundle exec rspec", ("line",)),
            ("BRANCHES=true bundle exec rspec", ("line", "branch")),
        ):
            with self.subTest(command=command):
                files = {"spec/spec_helper.rb": helper, "spec/app_spec.rb": "", **ci(command)}
                self.assertEqual(_simplecov_measures(files), measured)
        # The variable set for the step counts like one set on the command line.
        step = {"run": "bundle exec rspec", "env": {"BRANCHES": "true"}}
        workflow = {GITHUB_WORKFLOW: json.dumps({"jobs": {"t": {"runs-on": "ubuntu-latest", "steps": [step]}}})}
        files = {"spec/spec_helper.rb": helper, "spec/app_spec.rb": "", **workflow}
        self.assertEqual(_simplecov_measures(files), ("line", "branch"))

    def test_a_guard_the_environment_does_not_settle_is_unknown(self) -> None:
        """GitLab jobs get variables from the project's settings too, and a secret's value is not known."""
        helper = {"test/test_helper.rb": "SimpleCov.start if ENV['COVERAGE']\n", "test/app_test.rb": ""}
        step = {"run": "bundle exec rake test", "env": {"COVERAGE": "${{ secrets.COVERAGE }}"}}
        secret = {GITHUB_WORKFLOW: json.dumps({"jobs": {"t": {"runs-on": "ubuntu-latest", "steps": [step]}}})}
        for workflow in (ci_running("GitLab CI", "bundle exec rake test"), secret):
            with self.subTest(workflow=workflow):
                facts = project_facts({**helper, **workflow})
                self.assertEqual(_simplecov_measures({**helper, **workflow}), ())
                [unknown] = (found for found in facts.of(Unknown) if found.tools == ("SimpleCov",))
                self.assertEqual(
                    unknown.reason, "SimpleCov starts only if ENV['COVERAGE'], which its environment does not settle"
                )
                self.assertEqual(run_as(self, COVERAGE, {**helper, **workflow}, RUBY).status, Status.UNKNOWN)

    def test_a_minimum_behind_a_guard_the_environment_does_not_settle_is_unknown(self) -> None:
        guarded = "  minimum_coverage 90 if ENV['STRICT']\n  enable_coverage :branch if ENV['BRANCHES']\n"
        helper = {"test/test_helper.rb": f"SimpleCov.start do\n{guarded}end\n", "test/app_test.rb": ""}
        files = {**helper, **ci_running("GitLab CI", "bundle exec rake test")}
        [unknown] = (found for found in project_facts(files).of(Unknown) if found.tools == ("SimpleCov",))
        why = (
            "SimpleCov's minimum coverage applies only if ENV['STRICT'], which its environment does not settle; "
            "SimpleCov counts branches only if ENV['BRANCHES'], which its environment does not settle"
        )
        self.assertEqual(unknown.reason, why)
        runs = project_facts({**helper, **ci("STRICT=1 BRANCHES=1 bundle exec rake test")}).of(ToolRun)
        [run] = [run for run in runs if run.tool == "SimpleCov"]
        self.assertEqual((run.read, "line gated" in run.provides["coverage"]), (("test/test_helper.rb",), True))

    def test_a_variable_the_provider_documents_settles_a_guard(self) -> None:
        """GitLab sets CI and GITLAB_CI to `true` in every job; other variables stay unknown there (#589)."""
        for guard, measured in (
            ("ENV['CI']", ("line",)),
            ("ENV['GITLAB_CI'] == 'true'", ("line",)),
            ("!ENV['CI']", ()),
        ):
            with self.subTest(guard=guard):
                files = {
                    "test/test_helper.rb": f"SimpleCov.start if {guard}\n",
                    "test/app_test.rb": "",
                    **ci_running("GitLab CI", "bundle exec rake test"),
                }
                self.assertEqual(_simplecov_measures(files), measured)
                self.assertFalse([found for found in project_facts(files).of(Unknown) if found.tools == ("SimpleCov",)])
        # Started for sure, counting branches perhaps: lines are measured, branches unknown.
        branches = {"test/test_helper.rb": "SimpleCov.start do\n  enable_coverage :branch if ENV['B']\nend\n"}
        files = {**branches, "test/app_test.rb": "", **ci_running("GitLab CI", "bundle exec rake test")}
        self.assertEqual(_simplecov_measures(files), ("line",))
        [unknown] = (found for found in project_facts(files).of(Unknown) if found.tools == ("SimpleCov",))
        self.assertEqual(
            unknown.reason, "SimpleCov counts branches only if ENV['B'], which its environment does not settle"
        )

    def test_ruby_warnings_and_a_linter_are_both_needed(self) -> None:
        for files in (
            ci("RUBYOPT=-w bundle exec rspec", "bundle exec rubocop"),
            {".rspec": "--warnings\n", **ci("bundle exec rubocop")},
            {"test/test_helper.rb": "$VERBOSE = true\n", **ci("standardrb")},
        ):
            with self.subTest(files=files):
                self.assertEqual(run_as(self, COMPILER_WARNINGS, files, RUBY).status, Status.PASS)
        missing = run_as(self, COMPILER_WARNINGS, ci("bundle exec rubocop"), RUBY)
        self.assertEqual(missing.message, "the core of the Ruby warning settings is missing: Ruby warnings")

    def test_a_method_length_turned_off_in_the_examples_is_not_named_for_the_product(self) -> None:
        files = {"examples/.rubocop.yml": "Metrics/MethodLength:\n  Enabled: false\n", "examples/demo.rb": "puts 2\n"}
        result = run_as(self, FUNCTION_LIMITS, {**files, **ci("bundle exec rubocop")}, RUBY)
        self.assertNotIn("examples/.rubocop.yml turns", " ".join(result.details))

    def test_a_disabled_method_length_names_the_setting_and_asks_for_a_limit(self) -> None:
        """Metrics/MethodLength turned off still fails, and the fix is to turn it back on with a limit, not to add
        lizard (upstream #596)."""
        config = {".rubocop.yml": "Metrics/MethodLength:\n  Enabled: false\n"}
        turned_off = (
            ".rubocop.yml turns RuboCop's Metrics/MethodLength off (Metrics/MethodLength.Enabled: false): turn it back"
            " on, with a limit"
        )
        running = run_as(self, FUNCTION_LIMITS, {**config, **ci("bundle exec rubocop")}, RUBY)
        self.assertEqual(running.status, Status.FAIL)
        self.assertEqual(running.details, (turned_off,))
        not_running = run_as(self, FUNCTION_LIMITS, {**config, **ci("bundle exec rspec")}, RUBY)
        self.assertEqual(not_running.message, "function length is never limited")
        self.assertEqual(not_running.details[0], turned_off)
        every_metric = run_as(
            self, FUNCTION_LIMITS, {".rubocop.yml": "Metrics:\n  Enabled: false\n", **ci("rubocop")}, RUBY
        )
        self.assertIn("(Metrics.Enabled: false)", every_metric.details[0])

    def test_method_length_is_limited_by_rubocop_unless_disabled(self) -> None:
        expected = Result.passed("function length is limited with RuboCop's Metrics/MethodLength")
        self.assertEqual(run_as(self, FUNCTION_LIMITS, ci("bundle exec rubocop --parallel"), RUBY), expected)
        configured = {".rubocop.yml": "Metrics/MethodLength:\n  Max: 20\n"}
        self.assertEqual(
            run_as(self, FUNCTION_LIMITS, {**configured, **ci("rubocop")}, RUBY),
            Result.passed("function length is limited with RuboCop's Metrics/MethodLength (.rubocop.yml)"),
        )
        self.assertEqual(run_as(self, FUNCTION_LIMITS, configured, RUBY).status, Status.FAIL)  # configured, not run
        for config in ("Metrics/MethodLength:\n  Enabled: false\n", "Metrics:\n  Enabled: false\n"):
            with self.subTest(config=config):
                files = {".rubocop.yml": config, **ci("rubocop")}
                self.assertEqual(run_as(self, FUNCTION_LIMITS, files, RUBY).status, Status.FAIL)
        # Standard turns the Metrics cops off.
        self.assertEqual(run_as(self, FUNCTION_LIMITS, ci("standardrb"), RUBY).status, Status.FAIL)


class EnvironmentGuardTests(unittest.TestCase):
    def test_the_guard_around_a_line_is_read_from_its_blocks(self) -> None:
        start = re.compile(r"\bSimpleCov\.start\b")
        for text, guard in (
            ("SimpleCov.start\n", ""),
            ("# SimpleCov.start\n=begin\nSimpleCov.start\n=end\n", None),
            ("if ENV['A']\n  x\nelsif ENV['B']\n  SimpleCov.start\nend\n", "(!(ENV['A'])) && (ENV['B'])"),
            ("unless ENV['A']\n  x\nelse\n  SimpleCov.start\nend\n", "!(!(ENV['A']))"),
            ("if ENV['A'] then SimpleCov.start end\n", "ENV['A']"),
            ("if ENV['A']\n  [1].each do |x|\n    y\n  end\nend\nSimpleCov.start\n", ""),
            ("SimpleCov.start if ENV['A']\nSimpleCov.start unless ENV['B']\n", "(ENV['A']) || (!(ENV['B']))"),
            ("end\nSimpleCov.start if ENV['A']\n", "ENV['A']"),  # a stray `end` closes nothing
        ):
            with self.subTest(text=text):
                self.assertEqual(guarded(text, start), guard)

    def test_a_guard_holds_by_the_variables_ruby_reads(self) -> None:
        values = {"SET": "1", "EMPTY": "", "TRUE": "True"}
        for condition, expected in (
            ("ENV['EMPTY']", True),  # any string is true in Ruby
            ("ENV['UNSET']", False),
            ("ENV.key?('SET') && !ENV.key?('UNSET')", True),
            ("ENV.fetch('UNSET', 'yes') == 'yes'", True),
            ("ENV.fetch('UNSET', nil)", False),
            ("ENV['TRUE'].to_s.downcase == 'true'", True),
            ("'1' != ENV['SET']", False),
            ("ENV['UNSET'].nil? and not ENV['EMPTY'].empty?", False),
            ("ENV['SET'].to_i > 0", None),  # not followed
            ("ENV['UNSET'].to_i > 0", False),  # a guard CI never sets
            ("ENV['SET'] || ENV.fetch('UNSET', computed)", True),
            ("ENV['UNSET'].to_s.empty?", True),
            ("ENV['UNSET']&.downcase == 'true'", False),
            ("(ENV['SET']", True),  # an unclosed parenthesis closes at the end
            ("ENV.fetch('UNSET'", True),  # a call cut short reads nothing: no guard
        ):
            with self.subTest(condition=condition):
                self.assertEqual(holds(condition, values.get), expected)
        self.assertIsNone(holds("ENV['X'] && RUBY_ENGINE == 'ruby'", lambda _name: UNSETTLED))


class SecurityAndTypingTests(unittest.TestCase):
    def test_bundler_audit_audits_the_gems(self) -> None:
        for command in ("bundle audit check --update", "bundle exec bundler-audit"):
            with self.subTest(command=command):
                self.assertEqual(run_as(self, DEPENDENCY_AUDIT, {**GEMS, **ci(command)}, RUBY).status, Status.PASS)
        # With no gem declared there is none to audit.
        self.assertEqual(run_as(self, DEPENDENCY_AUDIT, ci("bundle install"), RUBY).status, Status.SKIP)
        self.assertEqual(run_as(self, DEPENDENCY_AUDIT, {**GEMS, **ci("bundle install")}, RUBY).status, Status.FAIL)

    def test_brakeman_or_rubocop_security_cops(self) -> None:
        result = run_in_layout(self, "Bundler Ruby", SECURITY_SCANNING, ci("bundle exec brakeman"))
        self.assertEqual(result, Result.passed("CI scans the code for security problems with brakeman"))
        rubocop = run_in_layout(self, "Bundler Ruby", SECURITY_SCANNING, ci("bundle exec rubocop"))
        self.assertEqual(rubocop, Result.passed("CI scans the code for security problems with RuboCop Security cops"))
        autocorrect = run_in_layout(self, "Bundler Ruby", SECURITY_SCANNING, ci("bundle exec rubocop -A"))
        self.assertEqual(autocorrect.status, Status.WARN)  # fix mode: a linter fails only on what it can't fix
        # Through its Rake task too, reading the Rakefile.
        rake = run_in_layout(self, "Bundler Ruby", SECURITY_SCANNING, {**RAKEFILE, **ci("bundle exec rake")})
        self.assertEqual(rake, Result.passed("CI scans the code for security problems with RuboCop Security cops"))
        runs = project_facts({**RAKEFILE, **GEMS, "lib/a.rb": "x = 1\n", **ci("bundle exec rake")}).of(ToolRun)
        [run] = (run for run in runs if run.tool == "RuboCop Security cops")
        self.assertEqual(run.read, ("Rakefile",))

    def test_sorbet_or_steep_type_check_and_strict_sigils_are_the_bonus(self) -> None:
        sorbet = {"lib/app.rb": "# typed: strict\nmodule App; end\n", **ci("bundle exec srb tc")}
        self.assertEqual(
            run_as(self, TYPE_CHECKING_CHECK, sorbet, RUBY),
            Result.passed("Sorbet runs; strict mode bonus: Sorbet (lib/app.rb)"),
        )
        lax = {"Steepfile": "target :lib do\nend\n", **ci("steep check")}
        self.assertEqual(
            run_as(self, TYPE_CHECKING_CHECK, lax, RUBY),
            Result.passed("Steep (Steepfile) runs", STRICT_HINT),
        )

    def test_reek_is_static_analysis(self) -> None:
        self.assertEqual(run_as(self, STATIC_ANALYSIS, ci("bundle exec reek"), RUBY), Result.passed("Reek runs"))


class DependencyTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_layout(self, "Bundler Ruby", DEPENDENCY_MANAGEMENT, files)

    def test_an_application_locks_its_gems(self) -> None:
        gems = GEMS
        self.assertEqual(
            self._run(gems),
            Result.warned(
                "dependencies are declared in Gemfile (Bundler) but not locked",
                BUNDLER_PACKAGES.lock_hint,
                cause="core-only",
            ),
        )
        locked = self._run({**gems, "Gemfile.lock": "GEM\n"})
        self.assertEqual(
            locked, Result.passed("dependencies are declared in Gemfile (Bundler) and locked in Gemfile.lock")
        )

    def test_a_gem_need_not_lock(self) -> None:
        gemspec = {"app.gemspec": 'Gem::Specification.new { |s| s.add_dependency "rack" }\n'}
        self.assertEqual(self._run(gemspec), Result.passed("dependencies are declared in app.gemspec (Bundler)"))
        self.assertEqual(self._run({}), Result.passed("no dependencies are declared"))

    def test_the_gemspec_licenses_are_a_choice(self) -> None:
        mit = "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        files = {"LICENSE": mit, "app.gemspec": 's.licenses = ["MIT", "Ruby"]\n'}
        result = run_in_layout(self, "Bundler Ruby", LICENSE, files)
        self.assertIn("app.gemspec declares MIT OR Ruby", result.details[0])
        self.assertEqual(
            run_in_layout(self, "Bundler Ruby", LICENSE, {**files, "app.gemspec": "s.license = 'MIT'\n"}).status,
            Status.PASS,
        )
        self.assertEqual(
            run_in_layout(self, "Bundler Ruby", LICENSE, {**files, "app.gemspec": "s.licenses = []\n"}).status,
            Status.PASS,
        )
        # A gemspec that names no license declares nothing to compare.
        unnamed = {**files, "app.gemspec": "s.name = 'app'\n"}
        self.assertEqual(run_in_layout(self, "Bundler Ruby", LICENSE, unnamed).status, Status.PASS)

    def test_installed_gems_and_packages_are_outputs(self) -> None:
        self.assertEqual(BUNDLE.artifact(".bundle/config"), ".bundle/")
        self.assertEqual(BUNDLE.artifact("app-0.1.0.gem"), "app-0.1.0.gem")
        self.assertIsNone(BUNDLE.artifact("lib/coverage/report.rb"))

    def test_the_platform_matrix_counts_ruby_versions_and_implementations(self) -> None:
        files = {
            GITHUB_WORKFLOW: """\
                jobs:
                  test:
                    runs-on: ${{ matrix.os }}
                    strategy:
                      matrix:
                        os: [ubuntu-latest, macos-latest]
                        ruby: ["3.4", jruby-10.0]
                    steps:
                      - uses: ruby/setup-ruby@v1
                        with:
                          ruby-version: ${{ matrix.ruby }}
                """
        }
        self.assertIn("2 Ruby versions (3.4, jruby-10.0)", run_as(self, PLATFORM_MATRIX, files, RUBY).message)


class RubyTestRunnerClaimTests(unittest.TestCase):
    def test_runners_and_test_files_are_test_runs(self) -> None:
        for line in (
            "rspec",
            "m test/models/user_test.rb",
            "turbo_tests",
            "parallel_rspec spec",
            "rails test",
            "ruby -Itest test/models/user_test.rb",
            "ruby test/test_user.rb",
        ):
            with self.subTest(line=line):
                run = RUBY_TESTS.claims(shell_command(line), Facts())
                self.assertIsNotNone(run)
                self.assertFalse(run and run.heuristic)

    def test_the_apps_rails_binstub_runs_the_tests(self) -> None:
        """`bin/rails test` and `bin/rails test:system` run the tests (upstream #482)."""
        for line in ("bin/rails test --fail-fast", "./bin/rails test:system", "rails test:all"):
            with self.subTest(line=line):
                self.assertIsNotNone(RUBY_TESTS.claims(shell_command(line), Facts()))
        self.assertIsNone(RUBY_TESTS.claims(shell_command("bin/rails test:prepare"), Facts()))

    def test_cucumber_runs_the_features(self) -> None:
        self.assertIsNotNone(CUCUMBER.claims(shell_command("cucumber --format progress"), Facts()))
        self.assertIsNone(CUCUMBER.claims(shell_command("rspec"), Facts()))

    def test_rake_test_and_spec_are_heuristic_test_runs(self) -> None:
        for line in ("rake test", "rake spec", "rake test TEST=test/x_test.rb"):
            with self.subTest(line=line):
                run = RUBY_TESTS.claims(shell_command(line), Facts())
                self.assertTrue(run and run.heuristic)

    def test_lookalikes_are_not_test_runs(self) -> None:
        for line in (
            "rails server",
            "rails",
            "ruby script.rb",
            "ruby -Ilib lib/user.rb",
            "node test/test_user.rb",
            "python test/test_user.rb",
            "rake build",
            "rake",
            "rspec-queue",
        ):
            with self.subTest(line=line):
                self.assertIsNone(RUBY_TESTS.claims(shell_command(line), Facts()))
