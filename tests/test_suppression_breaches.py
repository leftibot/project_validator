"""An inline suppression that names no rule it could name, or gives no reason, fails the check of the tool it silences
(docs/rules.md section 7), naming file and line; only where CI runs that tool."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import ClassVar

from project_validator.breaches import allowed, breached, breaches, breaching_files, costs_lines
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.mutation_testing import mutation_testing
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Result, Status
from project_validator.facts import Facts, Origin
from project_validator.facts.suppressions import FILE, KEY, Disabled, Suppression, Suppressions
from project_validator.strength import strengths, turned_off
from tests.support import github_job, make_context, product_result, run_check, temp_project

PYTHON = {"pyproject.toml": "[project]\nname = 'app'\n"}
RUFF = github_job("ubuntu-latest", "ruff check .")
RUST = {"Cargo.toml": "[package]\nname = 'app'\nversion = '0.1.0'\n"}
CLIPPY = github_job("ubuntu-latest", "cargo clippy -- -D warnings")


class RolesTests(unittest.TestCase):
    """Suppressions in examples, tools and tests are judged; in test data and vendored code they are not (#712)."""

    def _details(self, path: str) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
        files = {**PYTHON, **RUFF, "app/core.py": "x = 1\n", path: "import os  # noqa\n"}
        with temp_project(files) as root:
            result = static_analysis.run(make_context(root))
        return [(place.auxiliary, place.result.details) for place in result.places]

    def test_a_suppression_in_an_example_is_the_product_s(self) -> None:
        self.assertEqual(
            self._details("examples/demo.py"), [((), ("examples/demo.py:1: a ruff check suppression names no rule",))]
        )

    def test_a_suppression_in_tooling_is_the_product_s(self) -> None:
        self.assertEqual(
            self._details("tools/gen.py"), [((), ("tools/gen.py:1: a ruff check suppression names no rule",))]
        )

    def test_a_suppression_in_a_test_is_judged_in_the_tests_place(self) -> None:
        said = ("tests/test_a.py:1: a ruff check suppression names no rule",)
        self.assertEqual(self._details("tests/test_a.py"), [((), ()), (("only in test code",), said)])

    def test_test_data_and_vendored_code_are_not_judged(self) -> None:
        for path in ("tests/fixtures/bad.py", "vendor/lib.py"):
            self.assertEqual([details for _, details in self._details(path)], [()] * len(self._details(path)), path)


class PythonTests(unittest.TestCase):
    def test_a_noqa_naming_no_rule_or_giving_no_reason_fails(self) -> None:
        for line, why in (("x = 1  # noqa\n", "names no rule"), ("x = 1  # noqa: E501\n", "gives no reason")):
            with self.subTest(line=line):
                result = run_check(static_analysis, {**PYTHON, **RUFF, "app.py": f"import os\n{line}"})
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn(f"app.py:2: a ruff check suppression {why}", result.details)

    def test_a_reason_on_the_line_or_the_line_above_allows_it(self) -> None:
        for text in ("x = 1  # noqa: E501 - a long URL\n", "# The URL can't be split.\nx = 1  # noqa: E501\n"):
            with self.subTest(text=text):
                self.assertEqual(run_check(static_analysis, {**PYTHON, **RUFF, "app.py": text}).status, Status.PASS)

    def test_a_comment_in_a_test_file_turning_off_only_rules_wrong_for_tests_needs_no_reason(self) -> None:
        """`test_app.py` is a test by its name; `S101` (assert) is wrong for pytest code (#558)."""
        test = "def test_x():\n    assert 1  # noqa: S101\n"
        result = run_check(static_analysis, {**PYTHON, **RUFF, "app.py": "x = 1\n", "test_app.py": test})
        self.assertEqual(result.status, Status.PASS, result)

    def test_other_rules_beside_them_or_the_same_in_product_code_still_need_one(self) -> None:
        files = {"test_app.py": "def test_x():\n    assert 1  # noqa: S101, E501\n", "app.py": "x = 1  # noqa: S101\n"}
        result = run_check(static_analysis, {**PYTHON, **RUFF, **files})
        self.assertIn("test_app.py:2: a ruff check suppression gives no reason", result.details)
        self.assertIn("app.py:1: a ruff check suppression gives no reason", result.details)

    def test_a_test_file_s_comment_needing_no_reason_leaves_the_next_judged(self) -> None:
        test = "def test_x():\n    assert 1  # noqa: S101\n    x = 1  # noqa: E501\n"
        result = run_check(static_analysis, {**PYTHON, **RUFF, "app.py": "x = 1\n", "test_app.py": test})
        self.assertIn("test_app.py:3: a ruff check suppression gives no reason", result.details)

    def test_another_language_s_suppressions_leave_the_next_file_judged(self) -> None:
        files = {**PYTHON, **RUFF, "a.js": "// eslint-disable-next-line\nx = 1;\n", "app.py": "x = 1  # noqa\n"}
        self.assertIn(
            "Python: app.py:1: a ruff check suppression names no rule", run_check(static_analysis, files).details
        )

    def test_a_line_two_tools_obey_is_one_breach(self) -> None:
        both = github_job("ubuntu-latest", "ruff check .", "flake8 .")
        with temp_project({**PYTHON, **both, "app.py": "x = 1  # noqa\n"}) as root:
            found = list(breaches(make_context(root).facts, "Python", ".", "static-analysis", ("ruff check", "flake8")))
        self.assertEqual(len(found), 1, found)

    def test_the_tools_ran_decide_what_counts(self) -> None:
        with temp_project({**PYTHON, "app.py": "x = 1  # noqa\n"}) as root:
            facts = make_context(root).facts
        self.assertEqual(breaching_files(facts, "Python", ".", "static-analysis", ("ruff check",)), {"app.py"})
        self.assertEqual(breaching_files(facts, "Python", ".", "static-analysis", ()), frozenset())
        self.assertEqual(len(list(breaches(facts, "Python", ".", "static-analysis", ("ruff check",)))), 1)

    def test_the_summary_counts_each_fault_on_its_own(self) -> None:
        """A suppression naming no rule and one giving no reason are different faults (#683)."""
        for source, said in (
            ("x = 1  # noqa\n", "1 suppression names no rule"),
            ("x = 1  # noqa: E501\n", "1 suppression gives no reason"),
            ("x = 1  # noqa\ny = 2  # noqa\n", "2 suppressions name no rule"),
            ("x = 1  # noqa: E501\ny = 2  # noqa: E501\n", "2 suppressions give no reason"),
            (
                "x = 1  # noqa\ny = 2  # noqa\nz = 3  # noqa: E501\n",
                "2 suppressions name no rule and 1 gives no reason",
            ),
            (
                "x = 1  # noqa\ny = 2  # noqa: E501\nz = 3  # noqa: E501\n",
                "1 suppression names no rule and 2 give no reason",
            ),
        ):
            with self.subTest(source=source):
                result = run_check(static_analysis, {**PYTHON, **RUFF, "app.py": source})
                self.assertTrue(result.message.endswith(f", but {said}"), result.message)

    def test_it_counts_only_where_ci_runs_the_tool(self) -> None:
        files = {**PYTHON, **github_job("ubuntu-latest", "pylint app.py"), "app.py": "x = 1  # noqa\n"}
        self.assertEqual(run_check(static_analysis, files).status, Status.PASS)


class RustTests(unittest.TestCase):
    def test_a_clippy_allow_breaches_static_analysis_and_a_rustc_allow_compiler_warnings(self) -> None:
        source = "#[allow(clippy::too_many_arguments)]\nfn f() {}\n#[allow(dead_code)]\nfn g() {}\n"
        files = {**RUST, **CLIPPY, "src/lib.rs": source}
        analysis = run_check(static_analysis, files)
        self.assertIn("src/lib.rs:1: a clippy suppression gives no reason", analysis.details, analysis)
        warnings = run_check(compiler_warnings, files)
        self.assertIn("src/lib.rs:3: a rustc suppression gives no reason", warnings.details, warnings)

    def test_rust_s_own_reason_or_a_comment_above_allows_it(self) -> None:
        source = (
            '#[allow(clippy::too_many_arguments, reason = "the C signature is fixed")]\nfn f() {}\n'
            "// The FFI header fixes this signature.\n#[allow(clippy::too_many_arguments)]\nfn g() {}\n"
            "#[allow(clippy::too_many_arguments)] fn h() {}\n"
        )
        result = run_check(static_analysis, {**RUST, **CLIPPY, "src/lib.rs": source})
        self.assertEqual(
            [d for d in result.details if "src/lib.rs" in str(d)],
            ["src/lib.rs:6: a clippy suppression gives no reason"],
        )


_PER_FILE = "[project]\nname = 'app'\n[tool.ruff.lint.per-file-ignores]\n"
_PRODUCT = {"src/app/x.py": "x = 1\n" * 9, "src/b.py": "y = 2\n", "tests/test_x.py": "def test_x():\n    assert 1\n"}


def _per_file(entries: str) -> Result:
    """The product's static-analysis result: its tests have a place of their own (#714)."""
    return product_result(run_check(static_analysis, {"pyproject.toml": _PER_FILE + entries, **_PRODUCT, **RUFF}))


class ConfiguredSuppressionTests(unittest.TestCase):
    """docs/rules.md section 7 (#876): a rule switched off for some paths in configuration is a suppression; without
    a reason beside it, it fails its tool's check for the files it covers."""

    def test_an_entry_without_a_reason_fails_naming_it(self) -> None:
        result = _per_file('"src/app/*" = ["B006"]\n')
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "ruff check (pyproject.toml) runs, but 1 suppression gives no reason")
        self.assertEqual(result.details, ("pyproject.toml: ruff check B006 off for src/app/* gives no reason",))

    def test_a_reason_a_test_idiom_or_no_file_covered_is_no_breach(self) -> None:
        for entries in (
            '# defaults are rebuilt per call here\n"src/app/*" = ["B006"]\n',
            '"src/app/*" = ["B006"]  # defaults are rebuilt per call here\n',
            '"tests/*" = ["S101"]\n',
            '"other/*" = ["B006"]\n',
        ):
            with self.subTest(entries=entries):
                self.assertNotEqual(_per_file(entries).status, Status.FAIL)

    def test_a_listed_rule_off_for_product_paths_too_breaches(self) -> None:
        self.assertEqual(_per_file('"src/*" = ["S101"]\n').status, Status.FAIL)

    def test_only_the_files_it_covers_lose_their_lines(self) -> None:
        # A free entry before it is passed over, not the end of them.
        entries = '"tests/*" = ["S101"]\n"src/b.py" = ["B006"]\n'
        with temp_project({"pyproject.toml": _PER_FILE + entries, **_PRODUCT, **RUFF}) as root:
            facts = make_context(root).facts
        self.assertEqual(breaching_files(facts, "Python", ".", "static-analysis", ("ruff check",)), {"src/b.py"})
        # Not where its tool does not run, nor for another check.
        self.assertEqual(breaching_files(facts, "Python", ".", "static-analysis", ("pylint",)), frozenset())
        self.assertEqual(breaching_files(facts, "Python", ".", "type-checking", ("ruff check",)), frozenset())

    def test_a_glob_matches_by_name_too_and_a_test_file_by_name_keeps_its_listed_rules(self) -> None:
        """ruff matches a pattern against the file's name as well; `test_root.py` is a test by its name (#558)."""
        files = {**_PRODUCT, "test_root.py": "def test_r():\n    assert 1\n"}
        for entries, expected in (('"b.py" = ["B006"]\n', {"src/b.py"}), ('"*.py" = ["S101"]\n', {"src/b.py"})):
            with self.subTest(entries=entries):
                with temp_project({"pyproject.toml": _PER_FILE + entries, **files, **RUFF}) as root:
                    facts = make_context(root).facts
                found = breaching_files(facts, "Python", ".", "static-analysis", ("ruff check",))
                self.assertEqual(found - {"src/app/x.py"}, expected)

    def test_a_listed_rule_is_free_by_the_tool_s_own_files_alone(self) -> None:
        """A JSON file the glob matches outside the tests is none of ruff's."""
        files = {**_PRODUCT, "src/test_data.json": "{}\n"}
        with temp_project({"pyproject.toml": _PER_FILE + '"**/test_*" = ["S101"]\n', **files, **RUFF}) as root:
            facts = make_context(root).facts
        self.assertEqual(breaching_files(facts, "Python", ".", "static-analysis", ("ruff check",)), frozenset())
        self.assertEqual(turned_off(facts), ())

    def test_an_entry_breaches_in_the_unit_holding_the_files_it_covers(self) -> None:
        files = {
            "a/pyproject.toml": _PER_FILE.replace("app", "a") + '"x.py" = ["B006"]\n',
            "a/x.py": "x = 1\n",
            "a/z.py": "z = 1\n" * 3,
            "b/pyproject.toml": PYTHON["pyproject.toml"].replace("app", "b"),
            "b/y.py": "y = 1\n" * 4,
        }
        with temp_project({**files, **RUFF}) as root:
            facts = make_context(root).facts
        ran = ("ruff check",)
        for unit, expected in (("a", {"a/x.py"}), ("b", set())):
            with self.subTest(unit=unit):
                self.assertEqual(breaching_files(facts, "Python", unit, "static-analysis", ran), expected)
                said = list(breaches(facts, "Python", unit, "static-analysis", ran))
                self.assertEqual(len(said), len(expected))
        # a/x.py's 1 line of a's 4 fills nothing; b's files are not a's.
        found = breached(Result.passed("ruff runs"), facts, "Python", "a", "static-analysis", ran)
        self.assertAlmostEqual(found.fill, 3 / 4)
        self.assertEqual(
            breached(Result.passed("ok"), facts, "Python", "b", "static-analysis", ran).status, Status.PASS
        )

    def test_named_code_is_breached_apart_from_the_product(self) -> None:
        """A suppression without a reason in named code breaches in the named code's place, not the product's (#714)."""
        files = {**PYTHON, "src/app.py": "x = 1\n" * 9, "src/gen.py": "import os  # noqa: F401\n", **RUFF}
        with temp_project(files) as root:
            facts = make_context(root, auxiliary=("src/gen.py",)).facts
        ran = ("ruff check",)
        self.assertEqual(list(breaches(facts, "Python", ".", "static-analysis", ran)), [])
        named = breaching_files(facts, "Python", ".", "static-analysis", ran, ("src/gen.py",))
        self.assertEqual(named, {"src/gen.py"})
        self.assertEqual(breaching_files(facts, "Python", ".", "static-analysis", ran), frozenset())
        # The named code's place holds src/gen.py alone: its one line fills nothing.
        found = breached(Result.passed("ok"), facts, "Python", ".", "static-analysis", ran, ("src/gen.py",))
        self.assertEqual((found.status, found.fill), (Status.FAIL, 0.0))
        with temp_project(files) as root:
            result = static_analysis.run(make_context(root, auxiliary=("src/gen.py",)))
        self.assertEqual([place.result.status for place in result.places], [Status.PASS, Status.FAIL])

    def test_a_rule_off_for_named_code_alone_costs_its_lines(self) -> None:
        """Named code is judged, in a place of its own: a rule off there without a reason costs lines (#714)."""
        files = {"pyproject.toml": _PER_FILE + '"tools/*" = ["ALL"]\n', "src/app.py": "x = 1\n", "tools/gen.py": ""}
        with temp_project({**files, **RUFF}) as root:
            facts = make_context(root, auxiliary=("tools/",)).facts
        [disabled] = facts.of(Disabled)
        self.assertTrue(costs_lines(disabled, facts))

    def test_a_tool_with_no_files_of_its_own_breaches_nothing_for_paths(self) -> None:
        """The compiler's switch-offs hold everywhere; one for some paths covers none of its files."""
        disabled = Disabled(
            origin=Origin(path="setup.cfg"), tool="compiler", diagnostic="conversion", kind=KEY, scope=FILE
        )
        self.assertFalse(costs_lines(replace(disabled, glob="src/*"), Facts((disabled,))))

    def test_eslint_overrides_and_a_nested_clang_tidy(self) -> None:
        eslint = {
            "package.json": '{"name": "a", "version": "0.0.0"}\n',
            "src/a.js": "1\n",
            "eslint.config.js": 'export default [{ files: ["src/**"], rules: { "no-eval": "off" } }];\n',
        }
        result = run_check(static_analysis, {**eslint, **github_job("ubuntu-latest", "npx eslint .")})
        self.assertEqual(result.details, ("eslint.config.js: eslint no-eval off for src/** gives no reason",))
        cmake = "cmake_minimum_required(VERSION 3.20)\nproject(a CXX)\nadd_executable(a src/a.cpp sub/b.cpp)\n"
        clang_tidy = {
            "CMakeLists.txt": cmake,
            "src/a.cpp": "int main() {}\n",
            "sub/b.cpp": "int f() { return 1; }\n",
            ".clang-tidy": "Checks: 'bugprone-*'\n",
            "sub/.clang-tidy": "Checks: '-bugprone-narrowing-conversions'\nInheritParentConfig: true\n",
        }
        steps = github_job(
            "ubuntu-latest", "cmake -S . -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON", "run-clang-tidy -p build"
        )
        details = run_check(static_analysis, {**clang_tidy, **steps}).details
        expected = "sub/.clang-tidy: clang-tidy bugprone-narrowing-conversions off for ** gives no reason"
        self.assertIn(f"C++: {expected}", details)
        # Its folder's files alone.
        with temp_project({**clang_tidy, **steps}) as root:
            facts = make_context(root).facts
        self.assertEqual(breaching_files(facts, "C++", ".", "static-analysis", ("clang-tidy",)), {"sub/b.cpp"})

    def test_a_mutation_exclusion_is_judged_from_the_package_its_settings_serve(self) -> None:
        """`.cargo/mutants.toml`'s globs are from the package root, not `.cargo/`."""
        files = {**RUST, "src/lib.rs": "pub fn f() -> u8 {\n    1\n}\n", "src/gen.rs": "pub fn g() {}\n"}
        for config, details in (
            (
                'exclude_globs = ["src/gen.rs"]\n',
                [".cargo/mutants.toml: cargo-mutants off for src/gen.rs gives no reason"],
            ),
            ('# generated by build.rs\nexclude_globs = ["src/gen.rs"]\n', []),
        ):
            with self.subTest(config=config):
                result = run_check(mutation_testing, {**files, ".cargo/mutants.toml": config, **CARGO_MUTANTS})
                self.assertEqual([d for d in result.details if "cargo-mutants" in d], details)


class SwitchedOffPathsTests(unittest.TestCase):
    """docs/rules.md section 7 (#962): every rule off for some paths keeps them out of the tool's reach, as an
    exclusion does, with or without a reason; it is no suppression and costs no strength."""

    def test_the_paths_are_missed_with_or_without_a_reason(self) -> None:
        for entries in ('"src/app/*" = ["ALL"]\n', '# generated parsers\n"src/app/*" = ["ALL"]\n'):
            with self.subTest(entries=entries):
                result = _per_file(entries)
                self.assertEqual(result.status, Status.FAIL)
                self.assertEqual(result.message, "ruff check (pyproject.toml) runs, but not on all the code")
                self.assertIn("no run reaches src/app/ (9 lines, 90% of the Python lines)", result.details)

    def test_off_for_tests_alone_misses_no_product_code(self) -> None:
        self.assertEqual(_per_file('"tests/*" = ["ALL"]\n').status, Status.PASS)

    def test_off_for_tests_alone_or_no_file_still_weighs(self) -> None:
        """Reach judges product code only: tests left unlinted, or a glob matching nothing, cost the tool's strength
        as before."""
        for entries in ('"tests/*" = ["ALL"]\n', '"nothing" = ["ALL"]\n'):
            with self.subTest(entries=entries):
                with temp_project({"pyproject.toml": _PER_FILE + entries, **_PRODUCT, **RUFF}) as root:
                    facts = make_context(root).facts
                self.assertEqual(strengths(facts)["ruff check"], 0.5)

    def test_it_is_no_suppression_and_weighs_nothing(self) -> None:
        with temp_project({"pyproject.toml": _PER_FILE + '"src/app/*" = ["ALL"]\n', **_PRODUCT, **RUFF}) as root:
            facts = make_context(root).facts
        self.assertEqual(breaching_files(facts, "Python", ".", "static-analysis", ("ruff check",)), frozenset())
        self.assertNotIn("ruff check", strengths(facts))
        self.assertEqual([off.diagnostic for off in turned_off(facts)], ["ALL"])

    def test_off_for_every_path_leaves_the_run_nothing_naming_the_entry(self) -> None:
        result = _per_file('"**" = ["ALL"]\n')
        said = "its settings leave it no file to check: pyproject.toml: every rule off for **"
        self.assertTrue(any(said in detail for detail in result.details), result.details)

    def test_another_tool_still_reaches_them(self) -> None:
        both = github_job("ubuntu-latest", "ruff check .", "pylint src tests")
        files = {"pyproject.toml": _PER_FILE + '"src/app/*" = ["ALL"]\n', **_PRODUCT, **both}
        self.assertEqual(run_check(static_analysis, files).status, Status.PASS)

    def test_a_rule_off_everywhere_after_it_still_weighs(self) -> None:
        entries = "lint.per-file-ignores.'src/app/*' = ['ALL']\nlint.ignore = ['B006']\n"
        config = f"[project]\nname = 'app'\n[tool.ruff]\n{entries}"
        with temp_project({"pyproject.toml": config, **_PRODUCT, **RUFF}) as root:
            facts = make_context(root).facts
        self.assertEqual(strengths(facts)["ruff check"], 0.75)

    def test_a_subfolder_clang_tidy_switching_every_check_off(self) -> None:
        files = {
            "CMakeLists.txt": "project(a CXX)\nadd_executable(a a.cpp sub/b.cpp)\n",
            "a.cpp": "int main() {}\n",
            "sub/b.cpp": "int f() { return 1; }\n",
            ".clang-tidy": "Checks: 'bugprone-*'\n",
            "sub/.clang-tidy": "Checks: '-*'\n",
            **github_job(
                "ubuntu-latest", "cmake -S . -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON", "run-clang-tidy -p build"
            ),
        }
        details = run_check(static_analysis, files).details
        self.assertIn("C++: no run reaches sub/ (1 lines, 50% of the C++ lines)", details)


MUTMUT = github_job("ubuntu-latest", "pytest", "mutmut run", 'test -z "$(mutmut results)"')
CARGO_MUTANTS = github_job("ubuntu-latest", "cargo test", "cargo mutants")
STRYKER = {
    "package.json": '{"name": "a", "devDependencies": {"@stryker-mutator/core": "8"}}\n',
    "stryker.config.json": '{"thresholds": {"break": 80}}\n',
    **github_job("ubuntu-latest", "npx stryker run"),
}


class MutationSkipTests(unittest.TestCase):
    """A mutation skip marker switches the mutation tool off for its code: a suppression, allowed with a reason (an
    equivalent mutant), else a breach of `mutation-testing`."""

    def _breaches(self, files: dict[str, str]) -> list[str]:
        result = run_check(mutation_testing, files)
        return [str(detail) for detail in result.details if "suppression" in str(detail)]

    def test_mutmut_s_pragma_needs_a_reason(self) -> None:
        for source, found in (
            ("x = 1  # pragma: no mutate\n", ["app.py:1: a mutmut suppression gives no reason"]),
            ("x = 1  # pragma: no mutate - an equivalent mutant\n", []),
            ("# 1 and 2 behave alike here\nx = 1  # pragma: no mutate\n", []),
        ):
            with self.subTest(source=source):
                self.assertEqual(self._breaches({**PYTHON, **MUTMUT, "app.py": source}), found)

    def test_a_stryker_disable_needs_a_reason(self) -> None:
        for source, found in (
            (
                "// Stryker disable next-line all\nexport const a = 1;\n",
                ["src/a.js:1: a StrykerJS suppression gives no reason"],
            ),
            ("// Stryker disable next-line StringLiteral: an equivalent mutant\nexport const a = 'x';\n", []),
        ):
            with self.subTest(source=source):
                self.assertEqual(self._breaches({**STRYKER, "src/a.js": source}), found)

    def test_a_cargo_mutants_skip_needs_a_reason(self) -> None:
        for source, found in (
            ("#[mutants::skip]\nfn f() {}\n", ["src/lib.rs:1: a cargo-mutants suppression gives no reason"]),
            ("#[cfg_attr(test, mutants::skip)] // equivalent: both arms return 0\nfn f() {}\n", []),
        ):
            with self.subTest(source=source):
                self.assertEqual(self._breaches({**RUST, **CARGO_MUTANTS, "src/lib.rs": source}), found)


UNSAFE = "fn f(p: *const u8) -> u8 {\n    unsafe { *p }\n}\n"
STRICT_CLIPPY = github_job("ubuntu-latest", "cargo clippy -- -D warnings -D clippy::pedantic")


def _unsafe_breaches(files: dict[str, str]) -> list[str]:
    result = run_check(compiler_warnings, {**RUST, **STRICT_CLIPPY, **files})
    return [str(detail) for detail in result.details if "unsafe" in str(detail)]


class UnsafeRustTests(unittest.TestCase):
    """#661: each `unsafe` switches off the compiler's safety checks, so it needs a reason (a `// SAFETY:` comment)."""

    def test_an_unsafe_block_without_a_safety_comment_fails_compiler_warnings(self) -> None:
        result = run_check(compiler_warnings, {**RUST, **STRICT_CLIPPY, "src/lib.rs": UNSAFE})
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("src/lib.rs:2: an unsafe block gives no reason", result.details)

    def test_a_safety_comment_above_on_or_inside_it_allows_it(self) -> None:
        for code in (
            "    // SAFETY: the caller passes a valid pointer\n    unsafe { *p }\n",
            "    unsafe { *p } // SAFETY: the caller passes a valid pointer\n",
            "    unsafe {\n        // SAFETY: the caller passes a valid pointer\n        *p\n    }\n",
        ):
            with self.subTest(code=code):
                self.assertEqual(_unsafe_breaches({"src/lib.rs": f"fn f(p: *const u8) -> u8 {{\n{code}}}\n"}), [])

    def test_unsafe_fn_impl_trait_and_extern_blocks_each_need_one(self) -> None:
        code = 'pub unsafe fn f() {}\nunsafe impl Send for T {}\nunsafe trait U {}\nunsafe extern "C" {}\n'
        self.assertEqual(
            _unsafe_breaches({"src/lib.rs": code}),
            [
                "src/lib.rs:1: an unsafe fn gives no reason",
                "src/lib.rs:2: an unsafe impl gives no reason",
                "src/lib.rs:3: an unsafe trait gives no reason",
                "src/lib.rs:4: an unsafe extern block gives no reason",
            ],
        )

    def test_clippy_denying_undocumented_unsafe_blocks_before_merge_meets_it(self) -> None:
        for name, files in {
            "manifest": {"Cargo.toml": RUST["Cargo.toml"] + '[lints.clippy]\nundocumented_unsafe_blocks = "deny"\n'},
            "crate attribute": {"src/main.rs": "#![deny(clippy::undocumented_unsafe_blocks)]\nfn main() {}\n"},
            "flag, after a build": github_job(
                "ubuntu-latest", "cargo build", "cargo clippy -- -D warnings -D clippy::undocumented_unsafe_blocks"
            ),
            "warned, warnings denied": github_job(
                "ubuntu-latest", "cargo clippy -- -W clippy::undocumented_unsafe_blocks -D warnings"
            ),
        }.items():
            with self.subTest(name=name):
                self.assertEqual(_unsafe_breaches({"src/lib.rs": UNSAFE, **files}), [])

    def test_clippy_denying_undocumented_unsafe_blocks_allows_each_unsafe(self) -> None:
        """It weakens the compiler's strength then, instead of breaching (#932)."""
        files = {**RUST, **STRICT_CLIPPY, "src/lib.rs": "#![deny(clippy::undocumented_unsafe_blocks)]\n" + UNSAFE}
        with temp_project(files) as root:
            facts = make_context(root).facts
        found = [each.what for suppressions in facts.of(Suppressions) for each in allowed(suppressions, facts)]
        self.assertIn("an unsafe block", found)

    def test_the_lint_allowed_or_denied_without_a_clippy_run_meets_nothing(self) -> None:
        manifest = RUST["Cargo.toml"] + '[lints.clippy]\nundocumented_unsafe_blocks = "{}"\n'
        for level, command in (("allow", "cargo clippy -- -D warnings"), ("deny", "cargo build")):
            with self.subTest(level=level):
                files = {"Cargo.toml": manifest.format(level), "src/lib.rs": UNSAFE}
                files |= github_job("ubuntu-latest", command)
                with temp_project(files) as root:
                    found = list(breaches(make_context(root).facts, "Rust", ".", "compiler-warnings", ()))
                self.assertEqual(found, ["src/lib.rs:2: an unsafe block gives no reason"])

    PACKAGES: ClassVar[dict[str, str]] = {
        "Cargo.toml": '[workspace]\nmembers = ["a", "b"]\n',
        "a/Cargo.toml": "[package]\nname = 'a'\n",
        "b/Cargo.toml": "[package]\nname = 'b'\n",
        "a/src/lib.rs": UNSAFE,
        "b/src/lib.rs": UNSAFE,
    }

    def test_a_crate_s_own_level_excuses_its_own_unsafe_only(self) -> None:
        """docs/rules.md section 4: a manifest's `[lints]` reaches its own package (#900)."""
        files = {
            "Cargo.toml": '[workspace]\nmembers = ["a", "b"]\n',
            "a/Cargo.toml": "[package]\nname = 'a'\n" + '[lints.clippy]\nundocumented_unsafe_blocks = "deny"\n',
            "b/Cargo.toml": "[package]\nname = 'b'\n",
            "a/src/lib.rs": UNSAFE,
            "b/src/lib.rs": UNSAFE,
            **CLIPPY,
        }
        self.assertEqual(_unsafe_breaches(files), ["b: b/src/lib.rs:2: an unsafe block gives no reason"])

    def test_a_flag_excuses_the_unsafe_its_own_run_reaches(self) -> None:
        flag = "cargo clippy -- -D warnings -D clippy::undocumented_unsafe_blocks"
        files = {
            "a/Cargo.toml": "[package]\nname = 'a'\n",
            "b/Cargo.toml": "[package]\nname = 'b'\n",
            "a/src/lib.rs": UNSAFE,
            "b/src/lib.rs": UNSAFE,
            **github_job("ubuntu-latest", f"cd a && {flag}", "cd b && cargo clippy -- -D warnings"),
        }
        with temp_project(files) as root:
            found = list(breaches(make_context(root).facts, "Rust", "b", "compiler-warnings", ()))
            other = list(breaches(make_context(root).facts, "Rust", "a", "compiler-warnings", ()))
        self.assertEqual((found, other), (["b/src/lib.rs:2: an unsafe block gives no reason"], []))

    def test_a_run_in_the_package_s_folder_reaches_it_and_either_spelling_counts(self) -> None:
        lines = (
            "cd b/src && cargo clippy -- -D clippy::undocumented_unsafe_blocks",
            "cd b && cargo-clippy -- -D clippy::undocumented_unsafe_blocks",
        )
        found = [
            _unsafe_breaches({**self.PACKAGES, **github_job("ubuntu-latest", "cargo build", line)}) for line in lines
        ]
        self.assertEqual(found, [["a: a/src/lib.rs:2: an unsafe block gives no reason"]] * 2)

    def test_the_lint_warned_in_the_package_with_warnings_denied_on_its_run(self) -> None:
        files = {**self.PACKAGES, **github_job("ubuntu-latest", "cargo clippy -- -D warnings")}
        files["b/Cargo.toml"] += '[lints.clippy]\nundocumented_unsafe_blocks = "warn"\n'
        self.assertEqual(_unsafe_breaches(files), ["a: a/src/lib.rs:2: an unsafe block gives no reason"])

    def test_unsafe_in_vendored_code_is_not_judged(self) -> None:
        self.assertEqual(_unsafe_breaches({"src/lib.rs": "", "vendor/x/src/lib.rs": UNSAFE}), [])

    def test_unsafe_in_tests_is_judged_in_their_place(self) -> None:
        """Tests are judged at full strength (#714), and section 7 makes no exception for them (#712)."""
        found = _unsafe_breaches({"src/lib.rs": "", "tests/it.rs": UNSAFE})
        self.assertEqual(found, ["Rust (tests only): tests/it.rs:2: an unsafe block gives no reason"])


class DenoTests(unittest.TestCase):
    def test_a_deno_lint_ignore_without_a_reason_fails(self) -> None:
        """bewcloud, cliffy: `// deno-lint-ignore require-await` names the rule but not why."""
        files = {"deno.json": "{}\n", **github_job("ubuntu-latest", "deno lint"), "main.ts": ""}
        files["main.ts"] = "// deno-lint-ignore require-await\nexport async function f() {}\n"
        result = run_check(static_analysis, files)
        self.assertIn("main.ts:1: a deno lint suppression gives no reason", result.details, result)
        files["main.ts"] = (
            "// deno-lint-ignore require-await -- the interface needs a promise\nexport async function f() {}\n"
        )
        self.assertNotIn(
            "main.ts:1: a deno lint suppression gives no reason", run_check(static_analysis, files).details
        )


if __name__ == "__main__":
    unittest.main()


class BreachedTests(unittest.TestCase):
    """`breached`: a pass, warning or unknown with breaches fails, keeping its share; anything else is left as it is."""

    def _breached(self, result: Result, lines: int, check: str = "static-analysis") -> Result:
        """`app.py` holds `lines` breaching suppressions; `lib.py` 3 clean lines, `tools/x.py` 4."""
        source = "".join(f"x{index} = 1  # noqa\n" for index in range(lines))
        files = {**PYTHON, "app.py": source, "lib.py": "y = 1\n" * 3, "tools/x.py": "z = 1\n" * 4}
        with temp_project(files) as root:
            facts = make_context(root).facts
        return breached(result, facts, "Python", ".", check, ("ruff check",))

    def test_a_pass_or_warning_with_breaches_fails_keeping_the_lines_of_the_files_without_one(self) -> None:
        """app.py's 1 line of 8 breaches: the rest keep what they fill (#932)."""
        late = Result(status=Status.WARN, message="ruff runs late", floor=0.5, causes=("after-merge",))
        partial = Result(status=Status.PASS, message="ruff runs", share=0.6)
        cases = (
            (Result.passed("ruff runs"), 1.0),
            (Result.warned("ruff runs late", cause="core-only"), 0.5),
            (late, 0.75),  # what it fills: half gated before merge, half after (#930)
            (partial, 0.6),
        )
        for given, fill in cases:
            with self.subTest(given=given):
                found = self._breached(given, 1)
                self.assertEqual(
                    (found.status, found.message, found.details, found.causes),
                    (
                        Status.FAIL,
                        f"{given.message}, but 1 suppression names no rule",
                        ("app.py:1: a ruff check suppression names no rule",),
                        (),
                    ),
                )
                self.assertAlmostEqual(found.fill, fill * 7 / 8)

    def test_an_unknown_with_breaches_fails_keeping_its_known_floor_where_none_breaches(self) -> None:
        given = Result(status=Status.UNKNOWN, message="whether ruff runs is unknown", floor=0.25)
        found = self._breached(given, 2)
        self.assertEqual(found.status, Status.FAIL)
        self.assertAlmostEqual(found.fill, 0.25 * 7 / 9)

    def test_the_lines_of_the_files_without_one_keep_their_causes(self) -> None:
        """#937: a breaching file's lines are absent; the others keep what held them (after merge, here)."""
        late = Result(
            status=Status.WARN, message="", lines=(((), 0.5), (("after-merge",), 0.5)), causes=("after-merge",)
        )
        self.assertEqual(
            self._breached(late, 1).histogram, (((), 0.4375), (("after-merge",), 0.4375), (("absent",), 0.125))
        )

    def test_five_are_named_and_the_rest_counted(self) -> None:
        self.assertEqual(len(self._breached(Result.passed("ok"), 5).details), 5)
        self.assertEqual(self._breached(Result.passed("ok"), 6).details[5:], ("and 1 more",))
        self.assertEqual(self._breached(Result.passed("ok"), 7).details[5:], ("and 2 more",))

    def test_a_failure_a_skip_or_no_check_is_left_alone(self) -> None:
        for given, check in (
            (Result.failed("ruff fails"), "static-analysis"),
            (Result.skipped("no Python"), "static-analysis"),
            (Result.passed("ok"), ""),
        ):
            with self.subTest(given=given, check=check):
                self.assertEqual(self._breached(given, 1, check), given)
        self.assertEqual(self._breached(Result.passed("ok"), 0), Result.passed("ok"))


class AllowedTests(unittest.TestCase):
    """`allowed`: the suppressions that breach no check, which weaken their tool's strength instead (#932)."""

    def test_a_marker_that_cannot_name_a_rule_is_allowed_with_a_reason_alone(self) -> None:
        # Rust's `#[mutants::skip]` read with clippy's attributes: the marker's own tool decides.
        skip = Suppression(tool="cargo-mutants", justified=True)
        unreasoned = Suppression(rules=("clippy::unwrap_used",))
        found = Suppressions(origin=Origin(path="src/lib.rs"), tool="clippy", found=(skip, unreasoned))
        self.assertEqual(list(allowed(found, Facts((found,)))), [skip])
