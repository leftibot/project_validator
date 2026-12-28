"""Files a check skips (docs/rules.md section 4; `policy/skipped_files.toml`; #879): declarations hold nothing that
executes, so `coverage` and `sanitizers` leave them out, naming them; type tests count as their tests."""

from __future__ import annotations

import unittest

from project_validator.checks.coverage import coverage
from project_validator.checks.sanitizers import sanitizers
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.core import Check, Result, Status
from project_validator.facts import Facts, Origin
from project_validator.facts.skipped import SkippableFile
from project_validator.facts.testing import EmptyTests, TestFile, tests_of
from project_validator.questions.reach import product_files, skipped_kind, skips
from project_validator.runner import run_check
from tests.support import PUSH_TO_MAIN, github_job, make_context, temp_project

PYTHON = {"pyproject.toml": "[project]\nname = 'p'\n", "p/__init__.py": "x = 1\ny = 2\n"}
STUB = {"p/__init__.pyi": "x: int\ny: int\nz: int\n"}
PYTHON_TEST = {"tests/test_p.py": "def test_x():\n    assert True\n"}
TYPES = {
    "package.json": '{"name": "t", "types": "index.d.ts"}',
    "index.d.ts": "export declare function f(): void;\n",
}
TYPE_TEST = {"index.test-d.ts": "import {expectType} from 'tsd';\n"}
GATED = "pytest --cov=p --cov-branch --cov-fail-under=90"


def _run(selected: Check, files: dict[str, str], *steps: str) -> Result:
    with temp_project({**files, **github_job("ubuntu-latest", *steps)}) as root:
        return run_check(selected, make_context(root))


class SkippedKindTests(unittest.TestCase):
    def test_coverage_skips_declarations_and_sanitizers_build_time_code(self) -> None:
        for path in ("index.d.ts", "src/a.d.mts", "lib/b.d.cts", "p/__init__.pyi"):
            with self.subTest(path=path):
                self.assertEqual(skipped_kind(path, Facts()), "declaration")
        for path in ("index.ts", "a.py", "d.ts", "types.d.ts.map"):
            with self.subTest(path=path):
                self.assertEqual(skipped_kind(path, Facts()), "")
        self.assertEqual((skips("coverage"), skips("sanitizers")), ({"declaration"}, {"build-time"}))
        self.assertEqual((skips("static-analysis"), skips(None)), (frozenset(), frozenset()))

    def test_only_the_asking_check_leaves_them_out(self) -> None:
        with temp_project({**PYTHON, **STUB}) as root:
            facts = make_context(root).facts

            def paths(check: str | None) -> list[str]:
                return sorted(source.path for source in product_files("Python", ".", facts, check))

            self.assertEqual(paths("coverage"), ["p/__init__.py"])
            self.assertEqual(paths("static-analysis"), ["p/__init__.py", "p/__init__.pyi"])
            self.assertEqual(paths(None), ["p/__init__.py", "p/__init__.pyi"])


class TestsOfTests(unittest.TestCase):
    def test_tests_are_the_files_of_their_kinds(self) -> None:
        # Called here, not only at import, so that its mutants are tested.
        found = Facts(
            (
                TestFile(origin=Origin(path="a.test-d.ts"), language="TypeScript", kind="a"),
                TestFile(origin=Origin(path="b.ts"), language="TypeScript", kind="c"),
                EmptyTests(origin=Origin(path="e.ts"), language="TypeScript", kind="b"),
                EmptyTests(origin=Origin(path="f.ts"), language="TypeScript", kind="c"),
            )
        )
        definition = tests_of("a", "b", own_runs=True)
        self.assertEqual(
            (
                definition.describe,
                definition.kinds,
                definition.default,
                definition.from_test_units,
                definition.own_runs,
            ),
            ("a or b", ("a", "b"), False, True, True),
        )
        self.assertEqual(list(definition.found(found)), ["a.test-d.ts"])
        self.assertEqual(list(definition.placeholders(found)), [("e.ts", "e.ts: its tests have empty bodies")])
        self.assertFalse(tests_of("a").own_runs)


class CoverageTests(unittest.TestCase):
    def test_a_unit_of_declarations_only_is_not_asked(self) -> None:
        result = _run(coverage, TYPES, "npm test")
        self.assertEqual(
            result, Result.skipped("declarations hold nothing that executes: index.d.ts (1 line) not asked")
        )

    def test_a_unit_of_declarations_only_is_skipped_beside_units_judged(self) -> None:
        files = {
            "a-types/package.json": '{"name": "a"}',
            "a-types/index.d.ts": "export declare function f(): void;\n",
            "b/package.json": '{"name": "b"}',
            "b/index.ts": "export function f(): void {}\n",
        }
        result = _run(coverage, files, "npm test")
        self.assertEqual(
            {place.unit: place.result.status for place in result.places}, {"a-types": Status.SKIP, "b": Status.FAIL}
        )

    def test_declarations_beside_code_are_named_and_left_out_of_its_reach(self) -> None:
        # Outside what --cov=p measures: missed, but for the skip.
        result = _run(coverage, {**PYTHON, "stubs/p.pyi": STUB["p/__init__.pyi"], **PYTHON_TEST}, GATED)
        self.assertIs(result.status, Status.PASS)
        self.assertIn("declarations hold nothing that executes: stubs/p.pyi (3 lines) not asked", result.details)

    def test_declarations_are_left_out_of_what_runs_after_merge_reach(self) -> None:
        files = {**PYTHON, "stubs/p.pyi": STUB["p/__init__.pyi"], **PYTHON_TEST}
        with temp_project({**files, **github_job("ubuntu-latest", GATED, on=PUSH_TO_MAIN)}) as root:
            result = run_check(coverage, make_context(root))
        self.assertEqual((result.status, result.message), (Status.WARN, "pytest-cov runs only after merge"))
        self.assertEqual(result.details[-1], "declarations hold nothing that executes: stubs/p.pyi (3 lines) not asked")

    def test_other_checks_judge_declarations(self) -> None:
        result = _run(static_analysis, TYPES, "npm test")
        self.assertIs(result.status, Status.FAIL)
        self.assertFalse(any("declarations" in detail for detail in result.details), result.details)


class TypeTestTests(unittest.TestCase):
    def test_type_tests_count_as_the_tests_of_declarations(self) -> None:
        cases = (
            ({**TYPES, **TYPE_TEST}, "npx tsd", Status.PASS),
            ({**TYPES, **TYPE_TEST}, "npx vitest --typecheck", Status.PASS),
            ({**TYPES, **TYPE_TEST}, "npx lab -Y", Status.PASS),
            ({**TYPES, **TYPE_TEST}, "npx lab --types", Status.PASS),
            ({**TYPES, **TYPE_TEST}, "npx jest -Y", Status.FAIL),
            ({**TYPES, **TYPE_TEST}, "echo hi", Status.FAIL),
            # Only a type test runner runs type tests.
            ({**TYPES, **TYPE_TEST}, "npx jest", Status.FAIL),
            ({**TYPES, **TYPE_TEST}, "npx mocha", Status.FAIL),
            ({**TYPES, **TYPE_TEST}, "npx lab", Status.FAIL),
            ({"pyproject.toml": "[project]\nname = 'p'\n", **STUB}, "python -m mypy.stubtest p", Status.PASS),
            ({"pyproject.toml": "[project]\nname = 'p'\n", **STUB}, "stubtest p", Status.PASS),
            ({"pyproject.toml": "[project]\nname = 'p'\n", **STUB}, "echo hi", Status.FAIL),
            ({"pyproject.toml": "[project]\nname = 'p'\n", **STUB}, "pytest", Status.FAIL),
            ({**PYTHON, **STUB}, "pytest", Status.FAIL),
        )
        for files, step, status in cases:
            with self.subTest(step=step, files=sorted(files)):
                self.assertIs(_run(tests_run, files, step).status, status)

    def test_other_tests_count_whether_or_not_their_runner_runs(self) -> None:
        result = _run(tests_run, {**PYTHON, **PYTHON_TEST}, "echo hi")
        self.assertTrue(result.message.startswith("test_*.py"), result.message)

    def test_declarations_beside_tested_code_need_no_tests_of_their_own(self) -> None:
        self.assertIs(_run(tests_run, {**PYTHON, **STUB, **PYTHON_TEST}, "pytest").status, Status.PASS)


def _crate(name: str, *tables: str) -> str:
    return "\n".join((f'[package]\nname = "{name}"\nversion = "0.1.0"', *tables)) + "\n"


PROC_MACRO = "[lib]\nproc-macro = true"
WORKSPACE = {
    "Cargo.toml": '[workspace]\nmembers = ["app", "mac", "shared", "both", "tested"]\n'
    '[workspace.dependencies]\nshared = { path = "shared" }\n',
    "app/Cargo.toml": _crate(
        "app",
        '[dependencies]\nmac = { path = "../mac" }\nboth = { path = "../both" }',
        "[build-dependencies]\nshared = { workspace = true }",
        '[dev-dependencies]\ntested = { path = "../tested" }',
    ),
    "app/build.rs": "fn main() {}\n",
    "mac/Cargo.toml": _crate("mac", PROC_MACRO, '[dependencies]\nboth = { path = "../both" }'),
    "shared/Cargo.toml": _crate("shared"),
    "both/Cargo.toml": _crate("both"),
    "tested/Cargo.toml": _crate("tested"),
    **{f"{crate}/src/lib.rs": "pub fn f() {}\n" for crate in ("app", "mac", "shared", "both", "tested")},
}
MIRI = "cargo +nightly miri test"
BUILD_TIME = "build-time code runs in the compiler or the build, where no sanitizer reaches"


def _build_time(files: dict[str, str]) -> list[str]:
    with temp_project(files) as root:
        return sorted(found.origin.path for found in make_context(root).facts.of(SkippableFile))


# Build-time code however its manifests name it, beside code that is not.
MIXED_WORKSPACE = {
    "Cargo.toml": '[workspace]\nmembers = ["*"]\n[workspace.dependencies]\nw = { path = "w" }\n',
    # The legacy spelling; a dependency under a target, by path and through the workspace.
    "mac/Cargo.toml": _crate(
        "mac",
        "[lib]\nproc_macro = true",
        "[target.'cfg(unix)'.dependencies]\nhelper = { path = '../helper' }\nw = { workspace = true }",
    ),
    # A registry dependency named as a workspace one, and a path that is no string, change nothing.
    "app/Cargo.toml": _crate(
        "app",
        '[dependencies]\nw = "1"\nodd = { path = 1 }\nmac = { path = "../mac" }',
        '[build-dependencies]\ngen = { path = "../gen" }',
    ),
    # Its binaries run as programs, not in the build.
    "gen/Cargo.toml": _crate("gen", '[[bin]]\nname = "x"\npath = "tools/x.rs"'),
    "gen/src/main.rs": "fn main() {}\n",
    "gen/src/bin/tool.rs": "fn main() {}\n",
    "gen/tools/x.rs": "fn main() {}\n",
    "helper/Cargo.toml": _crate("helper"),
    "w/Cargo.toml": _crate("w"),
    # A Rust file in no crate.
    "tools/gen.rs": "fn main() {}\n",
    **{f"{crate}/src/lib.rs": "pub fn f() {}\n" for crate in ("mac", "app", "helper", "w", "gen")},
}


class BuildTimeTests(unittest.TestCase):
    def test_build_scripts_proc_macros_and_the_crates_only_they_use_are_build_time(self) -> None:
        # both: app uses it at run time too; tested: a dev-dependency, run by the tests.
        self.assertEqual(_build_time(WORKSPACE), ["app/build.rs", "mac/src/lib.rs", "shared/src/lib.rs"])

    def test_what_only_build_time_code_uses_is_build_time_however_it_is_named(self) -> None:
        files = MIXED_WORKSPACE
        built = ["gen/src/lib.rs", "helper/src/lib.rs", "mac/src/lib.rs"]
        self.assertEqual(_build_time(files), [*built, "w/src/lib.rs"])
        # A workspace dependency used at run time is not build-time.
        used = files["app/Cargo.toml"].replace('w = "1"', "w = { workspace = true }")
        self.assertEqual(_build_time({**files, "app/Cargo.toml": used}), built)
        # A crate in no workspace naming a workspace dependency.
        alone = {"Cargo.toml": _crate("c", "[dependencies]\nx = { workspace = true }"), "src/lib.rs": "pub fn f() {}\n"}
        self.assertEqual(_build_time(alone), [])

    def test_the_build_script_is_the_one_the_manifest_names(self) -> None:
        named = {"Cargo.toml": _crate("c").replace('version = "0.1.0"', 'version = "0.1.0"\nbuild = "gen/main.rs"')}
        source = {"src/lib.rs": "pub fn f() {}\n", "build.rs": "fn main() {}\n", "gen/main.rs": "fn main() {}\n"}
        self.assertEqual(_build_time({**named, **source}), ["gen/main.rs"])
        off = {"Cargo.toml": _crate("c").replace('version = "0.1.0"', 'version = "0.1.0"\nbuild = false')}
        self.assertEqual(_build_time({**off, **source}), [])

    def test_sanitizers_skips_build_time_code(self) -> None:
        result = _run(sanitizers, WORKSPACE, MIRI)
        self.assertIs(result.status, Status.PASS)
        self.assertIn(f"app: {BUILD_TIME}: app/build.rs (1 line) not asked", result.details)
        skipped = {place.unit: place.result for place in result.places if place.result.status is Status.SKIP}
        self.assertEqual(skipped["mac"], Result.skipped(f"{BUILD_TIME}: mac/src/lib.rs (1 line) not asked"))
        self.assertEqual(sorted(skipped), ["mac", "shared"])

    def test_other_checks_judge_build_time_code(self) -> None:
        result = _run(coverage, WORKSPACE, MIRI)
        self.assertFalse(any(place.result.status is Status.SKIP for place in result.places), result.places)


if __name__ == "__main__":
    unittest.main()


class ProductFilesTests(unittest.TestCase):
    def test_a_language_named_auxiliary_is_no_product_code(self) -> None:
        files = {"pyproject.toml": "[project]\nname = 'app'\n", "app.py": "", "tools/x.sh": "echo\n"}
        with temp_project(files) as root:
            facts = make_context(root, auxiliary=("python",)).facts
        self.assertEqual(product_files("Python", ".", facts), [])
        self.assertEqual(
            [source.path for source in product_files("Python", ".", facts, auxiliary=("python",))], ["app.py"]
        )
