"""Runs reach what they name: nub's package runner, biome's file selection, zshy's type checking, and Maven's `-pl`
modules (found going through the sample's wrong rows: zod, rodrigorodrigues)."""

from __future__ import annotations

import json
import unittest
from typing import ClassVar

from project_validator.checks.sanitizers import sanitizers
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.type_checking import type_checking
from project_validator.core import Check, Status
from project_validator.ecosystems.javascript.analysis import TSC
from project_validator.facts import Command
from project_validator.facts.analysis import ANALYSIS, TYPE_CHECK, Strictness
from project_validator.facts.tools import Run, claimed_by
from project_validator.questions import runs_of
from project_validator.questions.reach import reach, selected
from tests.support import GITHUB_WORKFLOW, checked_with_steps, ci, github_job, make_context, temp_project

_TS = {"package.json": json.dumps({"name": "app"}), "tsconfig.json": "{}", "src/a.ts": "export const a = 1;\n"}
_JUNIT = (
    "import org.junit.Test;\nimport static org.junit.Assert.assertEquals;\n"
    "class ATest {\n  @Test public void a() { assertEquals(1, A.one()); }\n}\n"
)
_MAIN = "class A {\n  static int one() { return 1; }\n}\n"


def _pom(*modules: str) -> str:
    listed = "".join(f"<module>{module}</module>" for module in modules)
    return f"<project><artifactId>root</artifactId><modules>{listed}</modules></project>"


def _units(check: Check, files: dict[str, str], *steps: str, language: str) -> dict[str, Status]:
    result = checked_with_steps(check, files, *steps)
    return {place.unit: place.result.status for place in result.places if place.ecosystem == language}


class NubTests(unittest.TestCase):
    def test_nub_exec_runs_the_package_s_binary(self) -> None:
        files = {
            **_TS,
            "package.json": json.dumps({"scripts": {"lint": "nub exec --node biome lint ."}}),
            "biome.json": "{}",
        }
        self.assertEqual(_units(static_analysis, files, "nub run lint", language="TypeScript"), {".": Status.PASS})


class BiomeFilesTests(unittest.TestCase):
    """Code no run reaches fails, whether a unit or a folder in one (ground-truth rule, 2026-12-08)."""

    def test_what_biome_ignores_is_not_reached(self) -> None:
        files = {**_TS, "biome.json": json.dumps({"files": {"ignore": ["src/gen"]}}), "src/gen/b.ts": "export {};\n"}
        self.assertEqual(_units(static_analysis, files, "npx biome lint .", language="TypeScript"), {".": Status.FAIL})

    def test_biome_2_includes_with_negations_ignore(self) -> None:
        selection = {"files": {"includes": ["**", "!src/gen"]}}
        files = {**_TS, "biome.json": json.dumps(selection), "src/gen/b.ts": "export {};\n"}
        self.assertEqual(_units(static_analysis, files, "npx biome lint .", language="TypeScript"), {".": Status.FAIL})

    def test_a_biome_configuration_that_does_not_parse_or_selects_nothing_ignores_nothing(self) -> None:
        for configuration in ("{", json.dumps({"files": []})):
            with self.subTest(configuration=configuration):
                files = {**_TS, "biome.json": configuration, "src/gen/b.ts": "export {};\n"}
                units = _units(static_analysis, files, "npx biome lint .", language="TypeScript")
                self.assertEqual(units, {".": Status.PASS})


class ZshyTests(unittest.TestCase):
    def test_zshy_type_checks_its_project_unless_told_never_to_fail(self) -> None:
        passed = _units(type_checking, _TS, "npx zshy --project tsconfig.json", language="TypeScript")
        self.assertEqual(passed, {".": Status.PASS})
        never = _units(type_checking, _TS, "npx zshy --fail-threshold never", language="TypeScript")
        self.assertNotEqual(never, {".": Status.PASS})


class VitestTypecheckTests(unittest.TestCase):
    """zod: vitest type checks its test files with tsc when its configuration or `--typecheck` asks."""

    def test_vitest_typecheck_is_type_checking(self) -> None:
        config = "export default defineConfig({ test: { typecheck: { include: ['**/*.test.ts'], enabled: true } } });\n"
        tests = {**_TS, "src/a.test.ts": "import { a } from './a';\n"}
        configured = _units(
            type_checking, {**tests, "vitest.config.ts": config}, "npx vitest run", language="TypeScript"
        )
        self.assertEqual(configured, {".": Status.PASS})
        flagged = _units(type_checking, tests, "npx vitest run --typecheck", language="TypeScript")
        self.assertEqual(flagged, {".": Status.PASS})
        plain = _units(type_checking, tests, "npx vitest run", language="TypeScript")
        self.assertNotEqual(plain, {".": Status.PASS})

    def _runs(self, files: dict[str, str], line: str) -> list[Run]:
        with temp_project({**files, **github_job("ubuntu-latest", line)}) as root:
            facts = make_context(root).facts
        return [run for command in facts.of(Command) if (run := claimed_by(TSC, command, facts)) is not None]

    def test_vitest_type_checks_its_units_as_strict_as_the_tsconfig_where_it_runs(self) -> None:
        web = {"web/package.json": json.dumps({"name": "w"}), "web/src/a.test-d.ts": "export const a = 1;\n"}
        for tsconfig, strict in (('{"compilerOptions": {"strict": true}}', True), ("{}", False)):
            with self.subTest(strict=strict):
                files = {**_TS, **web, "web/tsconfig.json": tsconfig}
                [run] = self._runs(files, "cd web && npx vitest run --typecheck")
                self.assertEqual((Strictness.STRICT in run.provides[TYPE_CHECK], run.paths), (strict, ("web",)))
                self.assertEqual(tuple(run.read), ("web/tsconfig.json",) if strict else ())

    def test_lab_s_types_option_type_checks_strictly(self) -> None:
        for line in ("npx lab -Y", "npx lab --types"):
            with self.subTest(line=line):
                [run] = self._runs(_TS, line)
                self.assertEqual(run.provides[TYPE_CHECK], frozenset({Strictness.CHECKS, Strictness.STRICT}))


_GO_TEST = 'package {0}\n\nimport "testing"\n\nfunc Test{1}(t *testing.T) {{ if {1}() != {2} {{ t.Fatal() }} }}\n'


class GoModulesTests(unittest.TestCase):
    """cli: `go test ./...` in the root does not enter script/ghmock's own module, unless a go.work joins them."""

    _FILES: ClassVar[dict[str, str]] = {
        "go.mod": "module example.com/a\n\ngo 1.22\n",
        "a.go": "package a\n\nfunc One() int { return 1 }\n",
        "a_test.go": _GO_TEST.format("a", "One", 1),
        "tools/go.mod": "module example.com/tools\n\ngo 1.22\n",
        "tools/b.go": "package tools\n\nfunc Two() int { return 2 }\n",
        "tools/b_test.go": _GO_TEST.format("tools", "Two", 2),
    }

    def test_a_nested_module_is_not_reached_from_the_root(self) -> None:
        found = _units(tests_run, self._FILES, "go test ./...", language="Go")
        self.assertEqual((found.get("."), found.get("tools")), (Status.PASS, Status.FAIL))

    def test_a_nested_unit_of_another_build_system_is_no_module_boundary(self) -> None:
        """web/ is an npm package, not a Go module: the root's `./...` reaches its Go code."""
        files = {**self._FILES, "web/package.json": '{"name": "web"}', "web/c.go": "package web\n"}
        found = _units(tests_run, files, "go test ./...", language="Go")
        self.assertEqual(found.get("web"), Status.PASS)

    def test_a_go_work_joins_them(self) -> None:
        files = {**self._FILES, "go.work": "go 1.22\n\nuse (\n\t.\n\t./tools\n)\n"}
        found = _units(tests_run, files, "go test ./...", language="Go")
        self.assertEqual((found.get("."), found.get("tools")), (Status.PASS, Status.PASS))

    def test_a_loop_over_module_folders_may_reach_each(self) -> None:
        loop = 'for dir in $(find . -name go.mod -exec dirname {} \\;); do\n  (cd "$dir" && go test ./...)\ndone'
        found = _units(tests_run, self._FILES, loop, language="Go")
        self.assertEqual((found.get("."), found.get("tools")), (Status.PASS, Status.PASS))

    def test_a_loop_of_waited_background_runs_reaches_each(self) -> None:
        """go-github's script/test.sh: each module's `go test` in the background, each `wait` checked."""
        loop = (
            "set -e\nfor dir in $(git ls-files '*go.mod' | xargs dirname); do\n"
            '  (cd "$dir" && go test ./...) &\n  PIDS="$PIDS $!"\ndone\n'
            'for pid in $PIDS; do\n  if ! wait "$pid"; then EXIT_CODE=1; fi\ndone\nexit "$EXIT_CODE"'
        )
        found = _units(tests_run, self._FILES, loop, language="Go")
        self.assertEqual((found.get("."), found.get("tools")), (Status.PASS, Status.PASS))

    def test_sanitizers_hold_where_the_race_run_reaches(self) -> None:
        """go-github: `go test -race ./...` in the root does not enter tools' module; a module without tests fails
        too: sanitizers are missing whether or not tests run (tests-run reports those)."""
        files = {**self._FILES, "empty/go.mod": "module example.com/empty\n\ngo 1.22\n", "empty/c.go": "package c\n"}
        found = _units(sanitizers, files, "go test -race ./...", language="Go")
        self.assertEqual(found, {".": Status.PASS, "tools": Status.FAIL, "empty": Status.FAIL})


class MavenProjectsTests(unittest.TestCase):
    """rodrigorodrigues: `mvn install -pl person-service` reached a separate Gradle project too."""

    _FILES: ClassVar[dict[str, str]] = {
        "pom.xml": _pom("a"),
        "a/pom.xml": "<project><artifactId>a</artifactId></project>",
        "a/src/main/java/A.java": _MAIN,
        "a/src/test/java/ATest.java": _JUNIT,
        "app/build.gradle": "plugins { id 'java' }\n",
        "app/src/main/java/A.java": _MAIN,
        "app/src/test/java/ATest.java": _JUNIT,
    }

    def test_pl_reaches_only_the_modules_it_names(self) -> None:
        found = _units(tests_run, self._FILES, "mvn -B install -pl a", language="JVM")
        self.assertEqual((found.get("."), found.get("app")), (Status.PASS, Status.FAIL))

    def test_an_eval_of_known_values_runs_what_they_say(self) -> None:
        """apache maven-verify: `eval "mvn … $ARGS $GOAL"` with both from the step's env, GOAL rewritten on Maven 3 by
        a literal replacement."""
        script = (
            'if [[ "$MAVEN_VERSION" == 3.* ]]; then GOAL="${GOAL//\\?run-its/run-its}"; fi\n'
            'eval "mvn --errors $ARGS $GOAL"'
        )
        step = {"run": script, "env": {"ARGS": "-B", "GOAL": '-P "?run-its" install -pl a'}}
        workflow = {"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": [step]}}}
        with temp_project({**self._FILES, GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            result = tests_run.run(make_context(root))
        found = {place.unit: place.result.status for place in result.places if place.ecosystem == "JVM"}
        self.assertEqual((found.get("."), found.get("app")), (Status.PASS, Status.FAIL))

    def test_pl_naming_a_module_that_is_gone_reaches_nothing(self) -> None:
        found = _units(tests_run, self._FILES, "mvn -B install -pl gone", language="JVM")
        self.assertEqual((found.get("."), found.get("app")), (Status.FAIL, Status.FAIL))


if __name__ == "__main__":
    unittest.main()


class SelectedTests(unittest.TestCase):
    """Which code an answer is about by what named it (#714)."""

    def test_none_is_every_file_names_pick_their_own_and_none_named_is_the_products(self) -> None:
        self.assertEqual([selected(name, None) for name in ("", "tools/")], [True, True])
        self.assertEqual([selected(name, ("tools/",)) for name in ("", "tools/", "docs/")], [False, True, False])
        self.assertEqual([selected(name, ()) for name in ("", "tools/")], [True, False])


class EmptyCodeTests(unittest.TestCase):
    def test_runs_whose_files_are_not_read_reach_all_of_code_with_no_lines(self) -> None:
        """Nothing is missed of code with no lines, however its runs reach it: no share to give (#757)."""
        files = {"pyproject.toml": "[project]\nname = 'app'\n", "src/app.py": "", **ci("ruff check $FILES")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertIsNone(reach("Python", ".", facts, runs_of(ANALYSIS, "Python", ".", facts)))
