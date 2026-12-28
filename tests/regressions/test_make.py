"""Expected failures for task-runner reading gaps the corpus audit found (Make, tox, hatch, php, deno, Maven, Gradle).

Each test asserts the behaviour the upstream issue asks for; it fails until the bug is fixed, when its decorator goes.
"""

from __future__ import annotations

import json
import unittest

from project_validator.core import Status
from project_validator.facts import Command, Unknown
from tests.support import (
    GITHUB_WORKFLOW,
    checks_named,
    github_job,
    project_facts,
    run_in_layout,
)

COMPILER_WARNINGS, STATIC_ANALYSIS, TESTS_RUN, WARNINGS_AS_ERRORS = checks_named(
    "compiler-warnings", "static-analysis", "tests-run", "warnings-as-errors"
)
CI = "ubuntu-latest"


def _expanded(files: dict[str, str]) -> list[tuple[str, ...]]:
    """The commands CI's commands run in turn (through a makefile, a task runner, a launcher)."""
    return [command.argv for command in project_facts(files).of(Command) if command.via]


def _unknowns(files: dict[str, str]) -> list[tuple[str, str]]:
    return [(unknown.subject, unknown.reason) for unknown in project_facts(files).of(Unknown)]


def _make(makefile: str, *lines: str, **files: str) -> dict[str, str]:
    """A project whose `Makefile` is `makefile`, with `files`, and a CI job that runs `lines`."""
    return {"Makefile": makefile, **files, **github_job(CI, *lines)}


class MakeVariableTests(unittest.TestCase):
    def test_assignments_and_command_line_overrides_are_expanded_into_recipes(self) -> None:
        """`GO ?= go` then `$(GO) test` runs `go test`; `make run FLAGS=-race` fills `$(FLAGS)` (gin, dune...)."""
        cases = {
            "?=": (_make("GO ?= go\ntest:\n\t$(GO) test -race ./...\n", "make test"), ("go", "test", "-race", "./...")),
            ":=": (
                _make("BIN := ./_boot/dune.exe\ntest:\n\t$(BIN) runtest\n", "make test"),
                ("./_boot/dune.exe", "runtest"),
            ),
            "=": (_make("CMD = xcodebuild $(ARG)\nt:\n\t$(CMD)\n", "make ARG=test t"), ("xcodebuild", "test")),
            "override": (
                _make("test:\n\tmake run FLAGS='-race -cover'\nrun:\n\tgo test $(FLAGS) ./...\n", "make test"),
                ("go", "test", "-race", "-cover", "./..."),
            ),
        }
        for name, (files, expected) in cases.items():
            with self.subTest(assignment=name):
                self.assertIn(expected, _expanded(files))

    def test_a_program_that_is_an_unknown_variable_is_reported_unknown(self) -> None:
        """`$(BUF) breaking` with no known BUF is an Unknown, not a command `$(BUF)` (opentelemetry-proto, swiper)."""
        files = _make("check:\n\t$(BUF) breaking --against .git#branch=main\n", "make check")
        self.assertNotIn(("$(BUF)", "breaking", "--against", ".git#branch=main"), _expanded(files))
        self.assertTrue(any("BUF" in reason for _, reason in _unknowns(files)), _unknowns(files))


class MakefileReadingTests(unittest.TestCase):
    def test_a_rule_with_a_trailing_comment_is_read(self) -> None:
        """`lint: deps ## Lint the spec` is a rule (self-documenting Makefiles: digitalocean/openapi)."""
        files = _make("lint: deps ## Lint the OpenAPI spec\n\tspectral lint api.yaml\ndeps:\n", "make lint")
        self.assertEqual(_expanded(files), [("spectral", "lint", "api.yaml")])

    def test_included_makefiles_are_followed_and_a_missing_target_is_unknown(self) -> None:
        """`include other.mk` brings its rules (cowboy's erlang.mk, koreader); a goal no rule defines is an Unknown."""
        included = _make("include other.mk\n", "make check", **{"other.mk": "check:\n\trebar3 dialyzer\n"})
        with self.subTest(case="include"):
            self.assertEqual(_expanded(included), [("rebar3", "dialyzer")])
        with self.subTest(case="missing target"):
            self.assertTrue(any("dialyze" in subject for subject, _ in _unknowns(_make("all:\n", "make dialyze"))))

    def test_pattern_rules_match_the_goals_they_cover(self) -> None:
        """`%:` and `lint-%:` rules match their goals (python/devguide, clap)."""
        cases = {
            "%": (_make("%: Makefile\n\tsphinx-build -M $@ . _build\n", "make html"), ("sphinx-build", "-M", "html")),
            "lint-%": (_make("lint-%:\n\tcargo clippy -- -D warnings\n", "make lint-full"), ("cargo", "clippy")),
        }
        for name, (files, prefix) in cases.items():
            with self.subTest(rule=name):
                self.assertTrue(any(argv[: len(prefix)] == prefix for argv in _expanded(files)), _expanded(files))

    def test_make_after_an_in_source_cmake_configure_runs_cmake_targets(self) -> None:
        """After `cmake .`, `make coverage` runs the `coverage` custom target's command (uber/h3)."""
        files = {
            "CMakeLists.txt": "cmake_minimum_required(VERSION 3.21)\nproject(p LANGUAGES C)\n"
            "add_custom_target(coverage COMMAND lcov --capture)\n",
            "src/a.c": "",
            **github_job(CI, "cmake -DENABLE_COVERAGE=ON .", "make", "make coverage"),
        }
        self.assertNotIn(("the makefile", "none is found where make runs"), _unknowns(files))
        self.assertIn(("lcov", "--capture"), _expanded(files))


HATCH_PYPROJECT = '[tool.hatch.envs.lint.scripts]\ncheck = "ruff check ."\n'


def _tox_project(tox_ini: str, job: dict[str, object]) -> dict[str, str]:
    """A project with `tox_ini` and a CI workflow whose one job is `job`."""
    return {"tox.ini": tox_ini, GITHUB_WORKFLOW: json.dumps({"jobs": {"build": {"runs-on": CI, **job}}})}


class PythonTaskRunnerTests(unittest.TestCase):
    def test_an_env_run_with_positional_arguments_runs_its_commands(self) -> None:
        """`tox -e winpy -- -n 2 test` runs `[testenv]`'s pytest despite the posargs (sqlfluff)."""
        tox_ini = "[tox]\nenvlist = py312, winpy\n[testenv]\ncommands = pytest {posargs}\n"
        for line in ("tox -e winpy -- -n 2 test", "python -m tox -e winpy -- -n 2 test"):
            with self.subTest(line=line):
                found = _expanded(_tox_project(tox_ini, {"steps": [{"run": line}]}))
                self.assertTrue(any(argv[:1] == ("pytest",) for argv in found), found)

    def test_tox_env_selects_the_environment_a_bare_tox_runs(self) -> None:
        """`tox run` with `TOX_ENV: py311` runs only py311's commands, not `docs` (pallets/flask)."""
        tox_ini = (
            "[tox]\nenv_list = py311, docs\n[testenv]\ncommands = pytest\n"
            "[testenv:docs]\ncommands = sphinx-build -W docs\n"
        )
        job: dict[str, object] = {"env": {"TOX_ENV": "py311"}, "steps": [{"run": "tox run"}]}
        found = _expanded(_tox_project(tox_ini, job))
        self.assertIn(("pytest",), found)
        self.assertNotIn(("sphinx-build", "-W", "docs"), found)

    def test_hatch_run_resolves_the_environment_script(self) -> None:
        """`hatch run lint:check` runs the script of `[tool.hatch.envs.lint.scripts]` (mkdocs)."""
        files = {"pyproject.toml": HATCH_PYPROJECT, **github_job(CI, "hatch run lint:check")}
        self.assertIn(("ruff", "check", "."), _expanded(files))


PHP_TEST = {"tests/AppTest.php": "<?php\nfinal class AppTest extends \\PHPUnit\\Framework\\TestCase {}\n"}
PHP_SCRIPTS = {"composer.json": json.dumps({"scripts": {"phpstan": "@php vendor/bin/phpstan analyse"}})}


class PhpLauncherTests(unittest.TestCase):
    def test_php_runs_the_script_that_follows(self) -> None:
        """`php vendor/bin/phpunit` runs PHPUnit, `@php vendor/bin/phpstan` PHPStan (monolog, composer)."""
        cases = {
            "php phpunit": (TESTS_RUN, {**PHP_TEST, **github_job(CI, 'php "vendor/bin/phpunit" --no-coverage')}),
            "composer @php phpstan": (
                STATIC_ANALYSIS,
                {**PHP_SCRIPTS, "phpstan.neon.dist": "parameters:\n  level: 8\n", **github_job(CI, "composer phpstan")},
            ),
            "simple-phpunit": (TESTS_RUN, {**PHP_TEST, **github_job(CI, "vendor/bin/simple-phpunit --verbose")}),
        }
        for name, (check, files) in cases.items():
            with self.subTest(case=name):
                result = run_in_layout(self, "Composer PHP", check, files)
                self.assertEqual(result.status, Status.PASS, result)


class DenoTaskTests(unittest.TestCase):
    def test_options_before_the_task_name_are_skipped(self) -> None:
        """`deno task --cwd sub --config deno.json build` runs `build` of `sub/deno.json` (denoland/std)."""
        files = {
            "sub/deno.json": '{"tasks": {"build": "wasmbuild --check"}}',
            **github_job(CI, "deno task --cwd sub --config deno.json build"),
        }
        self.assertNotIn(("the task --cwd", "no deno.json defines it"), _unknowns(files))
        self.assertIn(("wasmbuild", "--check"), _expanded(files))


POM_WITH_DEFAULT_GOAL = (
    "<project><build><defaultGoal>verify checkstyle:check</defaultGoal><plugins>"
    "<plugin><artifactId>maven-checkstyle-plugin</artifactId></plugin></plugins></build></project>\n"
)
CONVENTION_PLUGIN = (
    "tasks.withType<JavaCompile>().configureEach {\n"
    '    options.compilerArgs.addAll(listOf("-Xlint:all", "-Werror"))\n}\n'
)


class JvmBuildSettingTests(unittest.TestCase):
    def test_a_bare_mvn_runs_the_default_goal(self) -> None:
        """`mvn -B` with `<defaultGoal>verify checkstyle:check</defaultGoal>` runs tests and Checkstyle
        (apache/commons-lang)."""
        files = {
            "pom.xml": POM_WITH_DEFAULT_GOAL,
            "src/test/java/AppTest.java": (
                "import org.junit.jupiter.api.Test;\nclass AppTest { @Test void a() { assert true; } }\n"
            ),
            **github_job(CI, "mvn -B"),
        }
        for check in (TESTS_RUN, STATIC_ANALYSIS):
            with self.subTest(check=check.name):
                result = run_in_layout(self, "Maven Java", check, files)
                self.assertEqual(result.status, Status.PASS, result)

    def test_a_bare_gradle_runs_the_default_tasks(self) -> None:
        """`./gradlew` runs `defaultTasks`, in either DSL; with none it runs `help`, which tests nothing (#966)."""
        spec = "class AppSpec : FunSpec({})\n"
        for script, text, status in (
            ("build.gradle.kts", 'defaultTasks("clean", "build")\n', Status.PASS),
            ("build.gradle", "defaultTasks 'build'\n", Status.PASS),
            ("build.gradle.kts", "", Status.FAIL),
        ):
            for line in ("./gradlew", "gradle --no-daemon"):
                with self.subTest(script=script, text=text, line=line):
                    files = {script: text, "src/test/kotlin/AppSpec.kt": spec, **github_job(CI, line)}
                    self.assertEqual(run_in_layout(self, "Gradle Kotlin", TESTS_RUN, files).status, status)
        nested = {"app/build.gradle.kts": 'defaultTasks("test")\n', "src/test/kotlin/AppSpec.kt": spec}
        result = run_in_layout(self, "Gradle Kotlin", TESTS_RUN, {**nested, **github_job(CI, "gradle -p app")})
        self.assertEqual(result.status, Status.PASS, result)

    def test_compiler_flags_in_a_convention_plugin_are_the_build_settings(self) -> None:
        """Flags set in a Gradle convention plugin are the project's warning settings (junit5)."""
        files = {
            # Kotlin's own settings are in the build script, so only Java's come from the convention plugin.
            "build.gradle.kts": 'plugins {\n    kotlin("jvm")\n    id("my.java-conventions")\n}\n'
            "kotlin { compilerOptions { allWarningsAsErrors = true } }\n",
            "buildSrc/src/main/kotlin/my.java-conventions.gradle.kts": CONVENTION_PLUGIN,
            "src/main/java/App.java": "",
            **github_job(CI, "./gradlew build"),
        }
        for check in (COMPILER_WARNINGS, WARNINGS_AS_ERRORS):
            with self.subTest(check=check.name):
                result = run_in_layout(self, "Gradle Kotlin", check, files)
                self.assertEqual(result.status, Status.PASS, result)
