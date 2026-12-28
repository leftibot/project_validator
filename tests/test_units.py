"""Monorepos and mixed-language projects: the units of a project, and questions answered unit by unit."""

from __future__ import annotations

import json
import unittest

from project_validator.about import about
from project_validator.checks.coverage import coverage
from project_validator.cli import EXIT_FAILURE, EXIT_USAGE
from project_validator.core import Placed, Project, Result, Status
from project_validator.ecosystems.model import toml_members
from project_validator.ecosystems.python import _code_elsewhere
from project_validator.ecosystems.rust import _path_dependencies
from project_validator.facts import CiJob, Command, Facts, Origin, Unknown
from project_validator.facts.auxiliary import (
    TEST_CODE,
    AuxiliaryCode,
    Failsafe,
    NamedCode,
    Selectors,
    auxiliary_label,
    measured_as,
    selectors,
)
from project_validator.facts.structure import Unit
from project_validator.grid import MARKS
from project_validator.questions.analysis import static_analysis
from project_validator.questions.strict_mode import strict_mode_answers
from tests.layouts.github_action import ACTION
from tests.support import GITHUB_WORKFLOW, checks_named, json_output, make_context, temp_project
from tests.test_cli import run_cli
from tests.test_github_action import SELF_TEST


def _workflow(*steps: tuple[str, str | None]) -> dict[str, str]:
    """A GitHub workflow running each (command, working directory)."""
    runs = [{"run": run, **({"working-directory": directory} if directory else {})} for run, directory in steps]
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"test": {"runs-on": "ubuntu-latest", "steps": runs}}})}


def _package(name: str) -> dict[str, str]:
    return {
        f"packages/{name}/package.json": json.dumps({"name": name, "main": "index.js"}),
        f"packages/{name}/index.js": "",
    }


WORKSPACES = {
    "package.json": json.dumps({"private": True, "workspaces": ["packages/*"]}),
    **_package("a"),
    **_package("b"),
}
MIXED = {
    "CMakeLists.txt": "project(app CXX)\n",
    "src/main.cpp": "",
    "python/pyproject.toml": "[project]\nname = 'bindings'\n",
    "python/bindings/__init__.py": "",
}


def _units(files: dict[str, str]) -> list[tuple[str, tuple[str, ...], list[str]]]:
    with temp_project(files) as root:
        return [
            (unit.directory, unit.build_systems, sorted(unit.languages)) for unit in make_context(root).facts.of(Unit)
        ]


def _coverage(files: dict[str, str]) -> Result:
    with temp_project(files) as root:
        return coverage.run(make_context(root))


def _unreadable(files: dict[str, str]) -> list[tuple[str, str]]:
    """The subject and file of each unknown in a project of `files`."""
    with temp_project(files) as root:
        return [(fact.subject, fact.origin.path) for fact in make_context(root).facts.of(Unknown)]


class UnparsableManifestTests(unittest.TestCase):
    """A manifest that does not parse adds no units: units carry no unknown, and its dependency reader reports it."""

    def test_a_cargo_workspace_root(self) -> None:
        self.assertEqual(toml_members("workspace")("[workspace\nmembers = ['crates/*']\n"), ())
        files = {"Cargo.toml": "[workspace\nmembers = ['crates/*']\n", "crates/x/Cargo.toml": "[package]\n"}
        self.assertIn(("the Cargo settings", "Cargo.toml"), _unreadable(files))

    def test_a_cargo_manifest_with_path_dependencies(self) -> None:
        broken = "[package\nname = 't'\n[dev-dependencies]\nlib = { path = '../lib' }\n"
        self.assertEqual(_path_dependencies(broken), ())
        files = {"app/Cargo.toml": broken, "lib/Cargo.toml": "[package]\nname = 'lib'\n"}
        self.assertIn(("the Cargo settings", "app/Cargo.toml"), _unreadable(files))

    def test_a_polylith_project(self) -> None:
        files = {"projects/api/pyproject.toml": "[tool.polylith.bricks\n'../../bases/api' = 'api'\n"}
        with temp_project(files) as root:
            self.assertEqual(_code_elsewhere(Project(root)), {})
        self.assertIn(("the Python packages settings", "projects/api/pyproject.toml"), _unreadable(files))


class UnitTests(unittest.TestCase):
    def test_a_project_built_from_its_root_is_one_unit(self) -> None:
        nested = {"CMakeLists.txt": "", "src/CMakeLists.txt": "", "src/main.cpp": "", "test/CMakeLists.txt": ""}
        self.assertEqual(_units(nested), [(".", ("CMake",), ["C++"])])

    def test_workspace_members_are_units_of_their_own(self) -> None:
        self.assertEqual(
            _units(WORKSPACES),
            [(".", ("npm",), []), ("packages/a", ("npm",), ["JavaScript"]), ("packages/b", ("npm",), ["JavaScript"])],
        )
        cargo = {
            "Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n',
            **{f"crates/{name}/Cargo.toml": "[package]\n" for name in ("x", "y")},
            **{f"crates/{name}/src/lib.rs": "" for name in ("x", "y")},
        }
        self.assertEqual(
            _units(cargo),
            [(".", ("Cargo",), []), ("crates/x", ("Cargo",), ["Rust"]), ("crates/y", ("Cargo",), ["Rust"])],
        )
        # A broken root declares no workspace; the package below it is still its own.
        broken = {"package.json": "{", **_package("a")}
        self.assertEqual([unit for unit, _, _ in _units(broken)], [".", "packages/a"])
        go = {"go.work": "go 1.23\n\nuse (\n\t./api\n\t./cli\n)\n", "api/go.mod": "", "api/a.go": "", "cli/go.mod": ""}
        self.assertEqual([unit for unit, _, _ in _units(go)], [".", "api", "cli"])

    def test_yarn_workspaces_under_packages_and_vendored_projects(self) -> None:
        yarn = {"package.json": json.dumps({"workspaces": {"packages": ["packages/*"]}}), **_package("a")}
        self.assertEqual([unit for unit, _, _ in _units(yarn)], [".", "packages/a"])
        vendored = {"CMakeLists.txt": "", "main.c": "", "deps/lib/package.json": "{}", "deps/lib/x.js": ""}
        self.assertEqual([unit for unit, _, _ in _units(vendored)], ["."])

    def test_pnpm_workspace_members_are_units_of_their_own(self) -> None:
        """Each pnpm-workspace.yaml member is a unit with its directory's role (upstream #188)."""
        unnamed = {"packages/c/package.json": json.dumps({"private": True, "main": "x.js"}), "packages/c/x.js": ""}
        files = {
            "package.json": json.dumps({"private": True}),
            "pnpm-workspace.yaml": "packages:\n  - packages/*\n  - examples/*\n  - '!packages/skipped'\n",
            **unnamed,
            "examples/b/package.json": json.dumps({"private": True}),
            "examples/b/index.js": "",
        }
        with temp_project(files) as root:
            units = make_context(root).facts.of(Unit)
        self.assertEqual(
            [(unit.directory, unit.role) for unit in units],
            [(".", "product"), ("examples/b", "example"), ("packages/c", "product")],
        )

    def test_a_mixed_language_project_has_a_unit_per_build_root(self) -> None:
        self.assertEqual(_units(MIXED), [(".", ("CMake",), ["C++"]), ("python", ("Python packaging",), ["Python"])])

    def test_a_nested_package_is_a_unit_with_the_role_its_directory_tells(self) -> None:
        """A package below another of the same build system is a project of its own (upstream #188)."""
        for files, expected in (
            (
                {"Package.swift": "", "Sources/a.swift": "", "Benchmarks/Package.swift": "", "Benchmarks/b.swift": ""},
                [(".", "product"), ("Benchmarks", "benchmark")],
            ),
            (
                {"mix.exs": "", "installer/mix.exs": "", "integration_test/mix.exs": ""},
                [(".", "product"), ("installer", "product"), ("integration_test", "test")],
            ),
            (
                {"dbt_project.yml": "name: utils\n", "integration_tests/dbt_project.yml": "name: utils_tests\n"},
                [(".", "product"), ("integration_tests", "test")],
            ),
        ):
            with self.subTest(files=files), temp_project(files) as root:
                units = make_context(root).facts.of(Unit)
                self.assertEqual([(unit.directory, unit.role) for unit in units], expected)

    def test_an_auxiliary_unit_without_tests_of_its_own_is_not_asked_for_them(self) -> None:
        """Fuzz and benchmark packages need no tests (upstream #230); ones that have tests are judged for them."""
        files = {
            "Cargo.toml": "[package]\nname = 'app'\n",
            "src/lib.rs": "#[test]\nfn t() { assert!(true); }\n",
            "fuzz/Cargo.toml": "[package]\nname = 'app-fuzz'\n",
            "fuzz/fuzz_targets/a.rs": "",
            **_workflow(("cargo test", None)),
        }
        result = _check("tests-run", files)
        self.assertEqual((result.status, [place.unit for place in result.places]), (Status.PASS, ["."]), result)
        files["fuzz/src/lib.rs"] = "#[test]\nfn t() { assert!(true); }\n"
        self.assertEqual([place.unit for place in _check("tests-run", files).places], [".", "fuzz"])

    def test_benchmark_and_template_units_are_product(self) -> None:
        """Benchmark apps are product until named; a generator's template is product in its language, asked the
        same (puma, fluentd; #811)."""
        files = {
            "Gemfile": "source 'https://rubygems.org'\ngem 'rake'\n",
            "Gemfile.lock": "GEM\n",
            "lib/app.rb": "",
            "spec/app_spec.rb": "describe 'app' do\nend\n",
            "templates/new_gem/Gemfile": "gem 'rspec'\n",
            "templates/new_gem/lib/x.rb": "",
            "benchmarks/sinatra/Gemfile": "gem 'sinatra'\n",
            "benchmarks/sinatra/app.rb": "",
            **_workflow(("bundle exec rspec", None)),
        }
        for name in ("tests-run", "dependency-management"):
            with self.subTest(name), temp_project(files) as root:
                result = checks_named(name)[0].run(make_context(root))
                places = [place.unit for place in result.places]
                self.assertEqual(places, [".", "benchmarks/sinatra", "templates/new_gem"], result)

    def test_a_templates_migrations_are_checked_beside_the_products(self) -> None:
        """A project template's migrations are product in their language (koyo, upstream #188; #811)."""
        files = {
            "package.json": json.dumps({"name": "app"}),
            "migrations/0001-init.sql": "create table a (id int);\n",
            "blueprints/standard/package.json": json.dumps({"name": "app-name-here"}),
            "blueprints/standard/migrations/0001-users.sql": "create table users (id int);\n",
        }
        with temp_project(files) as root:
            result = checks_named("migration-safety")[0].run(make_context(root))
            self.assertEqual([place.unit for place in result.places], [".", "blueprints/standard"], result)

    def test_a_nested_build_file_that_is_no_project_of_its_own_is_its_parents(self) -> None:
        """CMake subdirectories, `{"type": "module"}` package.json files and fixture manifests join the unit above."""
        for files in (
            {"CMakeLists.txt": "", "lib/CMakeLists.txt": "", "lib/a.cpp": ""},
            {"package.json": json.dumps({"name": "app"}), "dist/package.json": json.dumps({"type": "module"})},
            {"pyproject.toml": "[project]\nname = 'app'\n", "tests/fixtures/x/pyproject.toml": "[project]\n"},
        ):
            with self.subTest(files=files):
                self.assertEqual([unit for unit, _, _ in _units(files)], ["."])


class MonorepoCoverageTests(unittest.TestCase):
    def test_each_unit_needs_coverage_and_findings_name_the_unit(self) -> None:
        result = _coverage({**WORKSPACES, **_workflow(("npx c8 node --test", "packages/a"))})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message,
            "packages/a: branch coverage is reported with c8, but no threshold fails CI when it falls; "
            "packages/b: no branch coverage measurement found in what CI runs",
        )

    def test_a_run_outside_the_project_covers_none_of_it(self) -> None:
        result = _coverage({**MIXED, **_workflow(("cd /tmp/other && gcovr --xml x", None))})
        self.assertIn("C++ and Python: no branch coverage measurement found in what CI runs", result.message)

    def test_a_run_from_the_root_covers_every_unit(self) -> None:
        result = _coverage({**WORKSPACES, **_workflow(("npx c8 --check-coverage --branches 80 node --test", None))})
        self.assertEqual(result.status, Status.PASS)
        self.assertEqual(result.message, "branch coverage is gated with c8")
        self.assertEqual([place.unit for place in result.places], ["packages/a", "packages/b"])

    def test_each_language_of_a_mixed_project_is_judged_where_it_is(self) -> None:
        both = _workflow(
            ("gcovr --xml cov.xml --fail-under-branch 80", None),
            ("coverage run --branch -m pytest", "python"),
            ("coverage report --fail-under 80", "python"),
        )
        result = _coverage({**MIXED, **both})
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("Python: branch coverage is gated with coverage.py", result.message)
        only_cpp = _coverage({**MIXED, **_workflow(("gcovr --xml cov.xml", None))})
        self.assertIn("Python: no branch coverage measurement found in what CI runs", only_cpp.message)


def _scripts(files: dict[str, str]) -> list[tuple[tuple[str, ...], str | None]]:
    """The workspace packages' scripts (`vitest <package>`) CI runs, and where."""
    with temp_project(files) as root:
        commands = make_context(root).facts.of(Command)
    return [(command.argv, command.directory) for command in commands if command.argv[0] == "vitest"]


MEMBERS = {
    **{f"packages/{name}/package.json": json.dumps({"scripts": {"test": f"vitest {name}"}}) for name in ("a", "b")},
    "packages/c/package.json": "{}",
}
CALLED_WORKFLOW = """on: workflow_call
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: gcovr --xml x
"""


def _nx_project(name: str, targets: dict[str, object]) -> dict[str, str]:
    return {f"packages/{name}/package.json": "{}", f"packages/{name}/project.json": json.dumps({"targets": targets})}


_NX_PLUGINS = [
    "nx-unknown-plugin",
    {"plugin": "@nx/vitest", "options": {"testTargetName": "test"}, "include": ["packages/c/*"]},
    {"plugin": "@nx/eslint/plugin", "options": {"targetName": "lint"}, "exclude": ["packages/c/*"]},
]
# An nx workspace: targets by project.json commands, a known executor or an unknown one, or a plugin's inference.
NX = {
    "package.json": json.dumps({"workspaces": ["packages/*"]}),
    "nx.json": json.dumps({"plugins": _NX_PLUGINS}),
    **_nx_project(
        "a", {"test": {"executor": "nx:run-commands", "options": {"commands": ["vitest a", {"command": "tsc"}]}}}
    ),
    **_nx_project("b", {"test": {"executor": "nx:run-commands", "options": {"command": "vitest b"}}}),
    **_nx_project("b2", {"test": {"executor": "@nx/jest:jest"}, "lint": {"executor": "custom:lint"}}),
    "packages/c/package.json": "{}",
}


class WorkspaceScriptTests(unittest.TestCase):
    def test_a_script_run_across_the_workspace_runs_each_packages_script(self) -> None:
        npm = {"package.json": json.dumps({"workspaces": ["packages/*"]}), **MEMBERS}
        pnpm = {
            "package.json": "{}",
            "pnpm-workspace.yaml": "packages:\n  - 'packages/*'\n  - '!packages/c'\n",
            **MEMBERS,
        }
        expected = [(("vitest", "a"), "packages/a"), (("vitest", "b"), "packages/b")]
        for files, line in (
            (npm, "npm run test --workspaces"),
            (npm, "npm test -ws"),
            (pnpm, "pnpm -r test"),
            (pnpm, "pnpm --filter ./packages/* run test"),
            (pnpm, "npx turbo run test"),
            (pnpm, "turbo test --filter=a"),
            (npm, "lerna run test"),
            (npm, "nx run-many -t test,lint"),
        ):
            with self.subTest(line=line):
                self.assertEqual(_scripts({**files, **_workflow((line, None))}), expected)
        self.assertEqual(_scripts({**npm, **_workflow(("nx graph", None), ("lerna version", None))}), [])
        broken = {"package.json": "{}", "pnpm-workspace.yaml": "packages: [", **MEMBERS}
        self.assertEqual(_scripts({**broken, **_workflow(("pnpm -r test", None))}), [])

    def test_package_json_and_pnpm_workspaces_add_up_wherever_the_workspace_is(self) -> None:
        both = {
            "package.json": json.dumps({"workspaces": ["packages/a"]}),
            "pnpm-workspace.yaml": "packages: [packages/b/]\n",
        }
        alone = {"pnpm-workspace.yaml": "packages: ['packages/*']\n"}
        expected = [(("vitest", "a"), "packages/a"), (("vitest", "b"), "packages/b")]
        for files in (both, alone):
            with self.subTest(files=files):
                self.assertEqual(_scripts({**files, **MEMBERS, **_workflow(("pnpm -r test", None))}), expected)
        nested = {f"js/{path}": text for path, text in {**alone, **MEMBERS}.items()}
        found = _scripts({**nested, **_workflow(("pnpm -r test", "js"))})
        self.assertEqual(found, [(("vitest", "a"), "js/packages/a"), (("vitest", "b"), "js/packages/b")])

    def test_a_filter_naming_packages_runs_only_their_scripts(self) -> None:
        named = {
            "package.json": json.dumps({"workspaces": ["packages/*"]}),
            **{
                f"packages/{name}/package.json": json.dumps(
                    {"name": f"@x/{name}", "scripts": {"test": f"vitest {name}"}}
                )
                for name in ("a", "b")
            },
        }
        only_a = [(("vitest", "a"), "packages/a")]
        both = [*only_a, (("vitest", "b"), "packages/b")]
        for line, expected in (
            ("pnpm --filter @x/a test", only_a),
            ("pnpm -F=@x/a run test", only_a),
            ("npm test -w packages/a", only_a),
            ("npm test -w ./packages/a", only_a),
            ("npm run test --workspace=@x/a", only_a),
            ("pnpm --filter @x/a --filter @x/b test", both),
            ("pnpm --filter '@x/*' test", both),  # a pattern: every package takes part
            ("pnpm --filter ./packages/a... test", both),
        ):
            with self.subTest(line=line):
                self.assertEqual(_scripts({**named, **_workflow((line, None))}), expected)

    def test_nx_runs_project_json_targets_and_those_its_plugins_infer(self) -> None:
        with temp_project({**NX, **_workflow(("nx run-many -t test,lint", None), ("nx format:check", None))}) as root:
            facts = make_context(root).facts
        ran = {(command.line, command.directory) for command in facts.of(Command)}
        expected = {
            ("vitest a", "packages/a"),
            ("tsc", "packages/a"),
            ("vitest b", "packages/b"),
            ("jest", "packages/b2"),
            ("vitest run", "packages/c"),
            ("eslint .", "packages/a"),
            ("prettier --check .", None),
        }
        self.assertLessEqual(expected, ran)
        self.assertNotIn(("eslint .", "packages/c"), ran)  # the plugin excludes it
        unknown = {found.subject: found.reason for found in facts.of(Unknown)}
        self.assertEqual(unknown["the nx target lint of packages/b2"], "its executor custom:lint is not read")

    def test_an_nx_target_in_a_file_that_does_not_parse_is_unknown(self) -> None:
        files = {**NX, "packages/a/project.json": "{", "nx.json": "{", **_workflow(("nx run-many -t test", None))}
        with temp_project(files) as root:
            facts = make_context(root).facts
        unknown = {found.subject: found.origin.path for found in facts.of(Unknown) if found.hides == "commands"}
        self.assertEqual(unknown["the nx target test of packages/a"], "packages/a/project.json")
        self.assertEqual(unknown["the nx target test of packages/c"], "nx.json")


def _roles(files: dict[str, str]) -> dict[str, str]:
    with temp_project(files) as root:
        return {unit.directory: unit.role for unit in make_context(root).facts.of(Unit)}


def _member(name: str, scripts: dict[str, str], **fields: object) -> dict[str, str]:
    manifest = {"name": f"@zod/{name}", "scripts": scripts, **fields}
    return {f"packages/{name}/package.json": json.dumps(manifest), f"packages/{name}/src/index.ts": ""}


# zod's layout: the library, and private packages that only test it, run by their test scripts.
ZOD = {
    "package.json": json.dumps({"private": True, "workspaces": ["packages/*"]}),
    **_member("zod", {"build": "tsc", "test": "vitest"}),
    **_member(
        "integration",
        {"test:all": "pnpm test:node", "test:node": "vitest"},
        private=True,
        dependencies={"@zod/zod": "workspace:*", "vitest": "^3"},
    ),
}


class CiTestPackageTests(unittest.TestCase):
    """A private, undepended-on workspace package CI runs only by its test scripts is a test unit (upstream #374)."""

    def test_a_private_package_ci_only_tests_is_a_unit_of_tests(self) -> None:
        ci = _workflow(("pnpm --filter @zod/zod build", None), ("pnpm --filter @zod/integration test:all", None))
        self.assertEqual(
            _roles({**ZOD, **ci}), {".": "product", "packages/integration": "test", "packages/zod": "product"}
        )

    def test_a_unit_of_tests_tests_the_packages_it_depends_on(self) -> None:
        ci = _workflow(("pnpm --filter @zod/integration test:all", None))
        files = {**ZOD, **_member("docs", {"build": "next build"}, private=True), **ci}
        with temp_project(files) as root:
            units = {unit.directory: unit for unit in make_context(root).facts.of(Unit)}
        self.assertEqual(units["packages/integration"].tests, ("packages/zod",))

    def test_a_test_script_is_test_or_named_after_it(self) -> None:
        for script in ("test", "test:unit", "test-e2e"):
            files = {**ZOD, **_member("integration", {script: "vitest"}, private=True)}
            with self.subTest(script=script):
                ci = _workflow((f"pnpm --filter @zod/integration {script}", None))
                self.assertEqual(_roles({**files, **ci})["packages/integration"], "test")

    def test_a_test_script_another_script_runs_counts_as_that_one(self) -> None:
        files = {**ZOD, **_member("integration", {"ci": "pnpm test:node", "test:node": "vitest"}, private=True)}
        ci = _workflow(("pnpm --filter @zod/integration ci", None))
        self.assertEqual(_roles({**files, **ci})["packages/integration"], "product")

    def test_the_root_and_auxiliary_units_keep_their_roles(self) -> None:
        root = json.dumps({"private": True, "workspaces": ["packages/*", "examples/*"], "scripts": {"test": "vitest"}})
        demo = {"examples/demo/package.json": json.dumps({"name": "demo", "private": True, "scripts": {"test": "x"}})}
        ci = _workflow(("pnpm test", None), ("pnpm --filter demo test", None))
        roles = _roles({**ZOD, "package.json": root, **demo, "examples/demo/index.ts": "", **ci})
        self.assertEqual((roles["."], roles["examples/demo"]), ("product", "example"))

    def test_a_manifest_that_is_no_object_is_passed_over(self) -> None:
        for text in ("[]", "{"):
            files = {**ZOD, "packages/broken/package.json": text, "packages/broken/index.ts": ""}
            with self.subTest(text=text):
                self.assertEqual(
                    _roles({**files, **_workflow(("pnpm -r test", None))}).get("packages/broken"), "product"
                )

    def test_a_package_ci_also_builds_or_never_runs_stays_the_products(self) -> None:
        for steps in (
            (("pnpm --filter @zod/integration test:all", None), ("pnpm --filter @zod/integration build", None)),
            (("pnpm --filter @zod/zod build", None),),
        ):
            files = {**ZOD, **_member("integration", {"test:all": "vitest", "build": "tsc"}, private=True)}
            with self.subTest(steps=steps):
                self.assertEqual(_roles({**files, **_workflow(*steps)})["packages/integration"], "product")

    def test_a_published_package_or_one_another_depends_on_stays_the_products(self) -> None:
        ci = _workflow(("pnpm --filter @zod/integration test:all", None))
        published = {**ZOD, **_member("integration", {"test:all": "vitest"})}
        self.assertEqual(_roles({**published, **ci})["packages/integration"], "product")
        depended = {**ZOD, **_member("app", {"build": "tsc"}, private=True, devDependencies={"@zod/integration": "*"})}
        self.assertEqual(_roles({**depended, **ci})["packages/integration"], "product")


class ReusableWorkflowTests(unittest.TestCase):
    def _facts(self, uses: str) -> tuple[list[str], list[str]]:
        caller = {
            GITHUB_WORKFLOW: json.dumps({"jobs": {"ci": {"uses": uses}}}),
            ".github/workflows/_build.yml": CALLED_WORKFLOW,
        }
        with temp_project(caller) as root:
            facts = make_context(root).facts
        return [job.id for job in facts.of(CiJob)], [unknown.subject for unknown in facts.of(Unknown)]

    def test_a_reusable_workflow_of_the_same_repository_is_read(self) -> None:
        for uses in ("./.github/workflows/_build.yml", "$/.github/workflows/_build.yml"):
            with self.subTest(uses=uses):
                jobs, unknowns = self._facts(uses)
                self.assertEqual(jobs, [f"{GITHUB_WORKFLOW}:ci → .github/workflows/_build.yml:build"])
                self.assertEqual(unknowns, [])

    def test_one_in_another_repository_or_missing_is_unknown(self) -> None:
        for uses in ("org/repo/.github/workflows/build.yml@v1", "./.github/workflows/missing.yml"):
            with self.subTest(uses=uses):
                self.assertEqual(self._facts(uses), ([], ["job ci"]))


COMPOSITE_ACTION = """name: build
inputs:
  tasks:
    default: build
  flags:
    default: false
runs:
  using: composite
  steps:
    - run: ./gradlew ${{ inputs.tasks }} --scan=${{ inputs.flags }}
      shell: bash
      continue-on-error: true
    - uses: $/.github/actions/nested
      with:
        targets: [lint, "${{ inputs.tasks }}"]
    - not a step
"""


class LocalActionTests(unittest.TestCase):
    def _facts(self, step: dict[str, object], files: dict[str, str]) -> tuple[list[tuple[str, ...]], list[str]]:
        workflow = {GITHUB_WORKFLOW: json.dumps({"jobs": {"ci": {"runs-on": "ubuntu-latest", "steps": [step]}}})}
        with temp_project({**workflow, **files}) as root:
            facts = make_context(root).facts
        return [command.argv for command in facts.of(Command)], [unknown.subject for unknown in facts.of(Unknown)]

    def test_a_local_composite_actions_steps_run_in_the_job_with_its_inputs(self) -> None:
        files = {
            ".github/actions/build/action.yml": COMPOSITE_ACTION,
            ".github/actions/nested/action.yaml": "runs:\n  using: composite\n  steps:\n    - run: echo lint\n",
        }
        commands, unknowns = self._facts({"uses": "./.github/actions/build", "with": {"tasks": "check"}}, files)
        self.assertEqual(commands, [("./gradlew", "check", "--scan=false"), ("echo", "lint")])
        self.assertEqual(unknowns, [])
        self.assertEqual(self._facts({"uses": "./.github/actions/nested/"}, files), ([("echo", "lint")], []))
        with temp_project(
            {
                **files,
                GITHUB_WORKFLOW: json.dumps(
                    {"jobs": {"ci": {"runs-on": "x", "steps": [{"uses": "./.github/actions/build"}]}}}
                ),
            }
        ) as root:
            [first, *_] = make_context(root).facts.of(Command)
        self.assertEqual(first.argv, ("./gradlew", "build", "--scan=false"))
        self.assertEqual([str(origin) for origin in first.via], [f"{GITHUB_WORKFLOW}:1:44 (jobs.ci.steps[0])"])
        self.assertEqual(str(first.origin), ".github/actions/build/action.yml:10:7 (runs.steps[0].run)")

    def test_javascript_and_docker_actions_run_their_own_code(self) -> None:
        node = {".github/actions/js/action.yml": "runs:\n  using: node20\n  main: index.js\n"}
        self.assertEqual(self._facts({"uses": "./.github/actions/js"}, node), ([], []))

    def test_a_missing_local_action_is_unknown(self) -> None:
        self.assertEqual(
            self._facts({"uses": "./.github/actions/gone"}, {}), ([], ["the action ./.github/actions/gone"])
        )

    def test_an_action_that_uses_itself_ends(self) -> None:
        looping = {
            ".github/actions/loop/action.yml": "runs:\n  using: composite\n  steps:\n"
            "    - uses: ./.github/actions/loop\n    - run: echo once\n"
        }
        commands, _ = self._facts({"uses": "./.github/actions/loop"}, looping)
        self.assertEqual(set(commands), {("echo", "once")})


# The product outweighs the script: auxiliary code at a third of the lines is product (docs/rules.md section 3).
HELPER_SCRIPTS = {
    "CMakeLists.txt": "project(app CXX)\n",
    "src/main.cpp": "int main() {\n" + "  int x = 0;\n" * 6 + "  return x;\n}\n",
    "scripts/release.py": "import sys\n",
    **_workflow(("cmake --build build", None)),
}
# Details no longer say this; the place's label does, once (upstream #549).
REPEATED = "here is auxiliary code"
PRACTICES = ("static-analysis", "code-formatting", "coverage", "tests-run", "type-checking", "compiler-warnings")


def _check(name: str, files: dict[str, str], auxiliary: tuple[str, ...] = (), primary: tuple[str, ...] = ()) -> Result:
    with temp_project(files) as root:
        return checks_named(name)[0].run(make_context(root, auxiliary=auxiliary, primary=primary))


def _place(result: Result, ecosystem: str) -> Placed:
    """The result's one place for `ecosystem`."""
    [found] = (place for place in result.places if place.ecosystem == ecosystem)
    return found


def _ecosystems(result: Result) -> set[str]:
    return {place.ecosystem for place in result.places}


class LanguageNamedTests(unittest.TestCase):
    """jsbeeb (#738): with more than one language, a result names its language, even when one is asked."""

    def test_a_result_names_its_language_when_the_project_has_more_than_one(self) -> None:
        files = {"package.json": "{}", "src/app.js": "const a = 1;\n", "tools/gen.py": "a = 1\n"}
        self.assertTrue(_check("type-checking", files).message.startswith("Python: no type checker runs"))

    def test_an_ecosystem_of_no_language_is_named_by_its_label(self) -> None:
        files = {"CMakeLists.txt": "project(a C)\nadd_executable(a a.c)\n", "a.c": "int main(void) { return 0; }\n"}
        result = _check("static-analysis", {**files, "tools/gen.py": "a = 1\n"})
        self.assertIn("CMake", result.message.split(":")[0], result.message)

    def test_a_project_of_one_language_is_not_labelled(self) -> None:
        self.assertTrue(_check("type-checking", {"tools/gen.py": "a = 1\n"}).message.startswith("no type checker runs"))


class AuxiliaryCodeTests(unittest.TestCase):
    """Code named by `--auxiliary` is judged, at half weight, and only by the checks auxiliary code is asked.

    The report says what named the code auxiliary.
    """

    def test_a_language_only_in_helper_scripts_is_product_by_default(self) -> None:
        """A C++ project's Python release script is product code until named."""
        for name in (*PRACTICES, "platform-matrix"):
            with self.subTest(name):
                result = _check(name, HELPER_SCRIPTS)
                python = _place(result, "Python")
                self.assertEqual((python.result.status, python.auxiliary), (Status.FAIL, ()))
                self.assertNotIn("tooling", result.message)

    def test_a_language_with_product_code_is_judged_as_the_products_in_its_helper_scripts_too(self) -> None:
        for name in (*PRACTICES, "platform-matrix"):
            with self.subTest(name):
                result = _check(name, {**HELPER_SCRIPTS, "src/gen.py": ""})
                python = _place(result, "Python")
                self.assertEqual((python.result.status, python.auxiliary), (Status.FAIL, ()))
                self.assertNotIn("auxiliary", result.message + "".join(result.details))

    def test_code_named_auxiliary_by_its_role_is_judged_where_asked_and_skipped_elsewhere(self) -> None:
        for name in (*PRACTICES, "platform-matrix"):
            with self.subTest(name):
                result = _check(name, HELPER_SCRIPTS, ("tooling",))
                python = _place(result, "Python")
                if name in ("coverage", "tests-run", "platform-matrix"):
                    self.assertEqual(python.result.status, Status.SKIP)
                    continue
                self.assertEqual((python.result.status, python.auxiliary), (Status.FAIL, ("tooling",)))
                self.assertIn("Python (auxiliary: tooling): ", result.message)
                self.assertNotIn(REPEATED, "".join(result.details))

    def test_code_is_named_by_its_language_or_ecosystem_or_a_directory_as_given(self) -> None:
        for named, ecosystem in (("Python", "Python"), ("scripts/", "Python")):
            with self.subTest(named):
                result = _check("static-analysis", HELPER_SCRIPTS, (named,))
                place = _place(result, ecosystem)
                self.assertEqual((place.result.status, place.auxiliary), (Status.FAIL, (named,)))
                self.assertIn(f"{ecosystem} (auxiliary: {named}): ", result.message)

    def test_named_code_at_a_third_of_its_units_code_is_product_and_the_report_says_so(self) -> None:
        """The failsafe (docs/rules.md section 3): naming the product's own language changes nothing, said once."""
        with temp_project(HELPER_SCRIPTS) as root:
            context = make_context(root, auxiliary=("c++",))
            result = checks_named("static-analysis")[0].run(context)
            notes = [detail.text for detail in about(context) if detail.subject == "failsafe"]
        self.assertEqual(_place(result, "C++").auxiliary, ())
        self.assertEqual(notes, ["c++ in .: 82% of the unit's code lines, so it is product"])

    def test_a_unit_of_named_code_alone_is_weighed_against_the_repository(self) -> None:
        """A unit with no product code is measured against the whole repository's code (2026-12-25)."""
        tools = {"tools/pyproject.toml": "[project]\nname = 'gen'\n", "tools/gen.py": "x = 1\n"}
        for lines, auxiliary in ((1, ("tools/",)), (6, ())):
            with (
                self.subTest(lines=lines),
                temp_project({**HELPER_SCRIPTS, **tools, "tools/gen.py": "x = 1\n" * lines}) as root,
            ):
                result = checks_named("static-analysis")[0].run(make_context(root, auxiliary=("tools/",)))
                [tools_place] = [place for place in result.places if place.unit == "tools"]
                self.assertEqual(tools_place.auxiliary, auxiliary)

    def test_build_files_are_code_lines(self) -> None:
        """A CMake project's build files weigh with its code: a one-line tool beside them stays auxiliary."""
        files = {**HELPER_SCRIPTS, "scripts/release.py": "import sys\n" * 5, "cmake/options.cmake": "set(X 1)\n" * 40}
        result = _check("static-analysis", files, primary=("c++",))
        self.assertEqual(_place(result, "Python").auxiliary, ("outside --primary c++",))

    def test_named_code_counts_together(self) -> None:
        """Three named folders of a fifth of the code each are product together."""
        files = {"src/a.py": "x = 1\n" * 4, **{f"{name}/b.py": "x = 1\n" * 2 for name in ("one", "two", "three")}}
        result = _check("static-analysis", files, ("one/", "two/", "three/"))
        self.assertEqual([place.auxiliary for place in result.places], [()])

    def test_the_note_names_each_name_counted_together(self) -> None:
        files = {"src/a.py": "x = 1\n" * 4, **{f"{name}/b.py": "x = 1\n" * 2 for name in ("one", "two")}}
        with temp_project(files) as root:
            notes = [
                detail.text
                for detail in about(make_context(root, auxiliary=("one/", "two/")))
                if detail.subject == "failsafe"
            ]
        self.assertEqual(notes, ["one/, two/ in .: 50% of the unit's code lines, so it is product"])

    def _failsafe_notes(self, padding: dict[str, str]) -> list[str]:
        """The failsafe's notes for tools/ beside 4 lines of product and `padding`."""
        files = {"src/a.py": "x = 1\n" * 4, "tools/b.py": "x = 1\n" * 2, **padding}
        with temp_project(files) as root:
            return [
                detail.text
                for detail in about(make_context(root, auxiliary=("tools/",)))
                if detail.subject == "failsafe"
            ]

    def test_tests_are_not_counted(self) -> None:
        """A unit's tests pad no count: the named code is a third of the code beside them."""
        notes = self._failsafe_notes({"tests/test_a.py": "def test_a():\n    pass\n" * 50})
        self.assertEqual(notes, ["tools/ in .: 33% of the unit's code lines, so it is product"])

    def test_vendored_code_is_not_counted(self) -> None:
        """Vendored code pads no count: a notebook, whose code cells count where other vendored files have no lines."""

        def notebook(lines: int) -> str:
            return json.dumps({"cells": [{"cell_type": "code", "source": ["x = 1\n"] * lines}]})

        files = {"a.ipynb": notebook(4), "tools/b.ipynb": notebook(2), "third_party/c.ipynb": notebook(100)}
        with temp_project(files) as root:
            found = about(make_context(root, auxiliary=("tools/",)))
        notes = [detail.text for detail in found if detail.subject == "failsafe"]
        self.assertEqual(notes, ["tools/ in .: 33% of the unit's code lines, so it is product"])

    def test_data_is_measured_in_files_against_the_units_data(self) -> None:
        """Named data at a third of the unit's data files is product, however few its lines (docs/rules.md section 3).

        Data is counted in files: binary files hold no lines.
        """
        files = {"src/a.py": "x = 1\n" * 30, "data/big.json": "[\n" + "1,\n" * 99 + "1\n]\n"}
        icons = {f"icons/{name}.svg": '<svg xmlns="http://www.w3.org/2000/svg"/>\n' for name in ("a", "b")}
        with temp_project({**files, **icons}) as root:
            context = make_context(root, auxiliary=("icons/",))
            result = checks_named("data-wellformed")[0].run(context)
            notes = [detail.text for detail in about(context) if detail.subject == "failsafe"]
        self.assertEqual([place.auxiliary for place in result.places if place.ecosystem == "File formats"], [()])
        self.assertEqual(notes, ["icons/ in .: 67% of the unit's data files, so it is product"])

    def test_lock_files_are_not_counted(self) -> None:
        """A package manager writes its lock files: they pad no count."""
        files = {
            "package.json": '{"name": "a"}\n',
            "package-lock.json": '{"lockfileVersion": 3}\n',
            "pnpm-lock.yaml": "lockfileVersion: '9.0'\n",
            "data/a.json": "{}\n",
            "src/a.js": "x = 1\n" * 30,
        }
        result = _check("data-wellformed", files, ("data/",))
        self.assertEqual([place.auxiliary for place in result.places if place.ecosystem == "Data"], [()])

    def test_a_notebook_counts_its_code_cells(self) -> None:
        """A notebook's outputs are no code: its code cells' lines are counted, not the file's."""
        output = {"output_type": "display_data", "data": {"image/png": ["A" * 70 + "\n"] * 200}, "metadata": {}}
        cell = {"cell_type": "code", "source": ["x = 1\n"], "outputs": [output], "metadata": {}, "execution_count": 1}
        notebook = json.dumps({"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}, indent=1)
        files = {"src/a.py": "x = 1\n" * 30, "notebooks/plot.ipynb": notebook}
        result = _check("static-analysis", files, ("notebooks/",))
        self.assertEqual(
            [place.auxiliary for place in result.places if place.ecosystem == "Jupyter"], [("notebooks/",)]
        )

    def test_a_finding_about_auxiliary_code_alone_is_labelled_too(self) -> None:
        result = _check("type-checking", HELPER_SCRIPTS, ("tooling",))  # C++ is skipped: no known type checker
        self.assertEqual(result.status, Status.FAIL)
        self.assertTrue(result.message.startswith("Python (auxiliary: tooling): no type checker runs"), result.message)
        self.assertTrue(all(detail.startswith("Python (auxiliary: tooling): ") for detail in result.details))
        self.assertNotIn(REPEATED, "".join(result.details))

    def test_the_label_names_everything_that_named_the_code(self) -> None:
        result = _check("static-analysis", {**HELPER_SCRIPTS, "docs/conf.py": ""}, ("tooling", "docs"))
        self.assertIn(" and Python (auxiliary: docs, tooling): ", result.message)

    def test_auxiliary_code_beside_the_product_s_in_one_unit_has_its_own_place(self) -> None:
        """Kotlin named auxiliary beside Java, both JVM in the root: a place each, only Kotlin's auxiliary (#934)."""
        files = {"build.gradle": "plugins { id 'java' }\n", "src/main/java/A.java": "", "tools/B.kt": ""}
        result = _check("static-analysis", files, ("kotlin",))
        java, kotlin = (place for place in result.places if place.ecosystem == "JVM")
        self.assertEqual((java.auxiliary, kotlin.auxiliary), ((), ("kotlin",)))
        self.assertTrue(java.result.message.startswith("no static analyzer runs"), java.result.message)
        self.assertIn("Java and Kotlin (auxiliary: kotlin): no static analyzer runs", result.message)
        self.assertNotIn(REPEATED, "".join(kotlin.result.details))

    def test_a_run_in_the_scripts_directory_or_from_the_root_counts(self) -> None:
        for directory, auxiliary in (("scripts", ()), (None, ()), ("scripts", ("tooling",)), (None, ("tooling",))):
            with self.subTest((directory, auxiliary)):
                steps = (
                    ("cmake --build build", None),
                    ("ruff check .", directory),
                    ("coverage run --branch -m pytest", directory),
                    ("coverage report --fail-under 80", directory),
                )
                files = {**HELPER_SCRIPTS, **_workflow(*steps)}
                for name in ("static-analysis", "coverage") if not auxiliary else ("static-analysis",):
                    python = _place(_check(name, files, auxiliary), "Python")
                    self.assertEqual(python.result.status, Status.PASS, python.result.message)

    def test_a_run_only_in_auxiliary_code_does_not_speak_for_the_product(self) -> None:
        files = {"pyproject.toml": "[project]\nname = 'app'\n", "src/app.py": "", "scripts/release.py": ""}
        files |= _workflow(("ruff check .", "scripts"))
        self.assertEqual(_place(_check("static-analysis", files), "Python").result.status, Status.PASS)
        named = _check("static-analysis", files, ("tooling",))
        python = [(place.auxiliary, place.result.status) for place in named.places if place.ecosystem == "Python"]
        # The scripts are a place of their own beside the product's (#714).
        self.assertEqual(python, [((), Status.FAIL), (("tooling",), Status.PASS)])

    def test_named_code_a_practice_reaches_is_a_place_of_its_own(self) -> None:
        """A setting reaching the unit reaches its named code too: the same answer, in an auxiliary place (#714)."""
        files = {
            "CMakeLists.txt": "project(app CXX)\nadd_compile_options(-Wall)\n"
            "add_executable(app src/a.cpp tools/gen.cpp)\n",
            "src/a.cpp": "int main() {\n  return 0;\n}\n",
            "tools/gen.cpp": "int gen() { return 1; }\n",
            **_workflow(("cmake -B build && cmake --build build", None)),
        }
        result = _check("compiler-warnings", files, ("tools/",))
        cxx = [(place.auxiliary, place.result.status) for place in result.places if place.ecosystem == "C++"]
        self.assertEqual(cxx, [((), Status.WARN), (("tools/",), Status.WARN)])

    def test_named_data_files_are_a_place_of_their_own(self) -> None:
        """A broken JSON file in named code is its auxiliary place's, not the product's (#714)."""
        product = {f"data/{name}.json": "{}" for name in ("a", "b", "c")}
        files = {"package.json": '{"name": "app"}', **product, "tools/b.json": "{"}
        result = _check("data-wellformed", files, ("tools/",))
        said = [(place.auxiliary, place.result.message) for place in result.places]
        parse = "4 JSON files parse today, but nothing in CI checks them"
        self.assertEqual(said, [((), parse), (("tools/",), "1 JSON file does not parse")])

    def test_vendored_code_is_not_judged(self) -> None:
        files = {**HELPER_SCRIPTS, "third_party/tool/helper.py": ""}
        del files["scripts/release.py"]
        for auxiliary in ((), ("third_party/",)):
            self.assertNotIn("Python", _ecosystems(_check("static-analysis", files, auxiliary)))

    def test_a_project_of_only_scripts_is_all_product_until_named(self) -> None:
        scripts = {"scripts/release.py": "", **_workflow(("echo build", None))}
        result = _check("static-analysis", scripts)
        self.assertEqual((result.status, _place(result, "Python").auxiliary), (Status.FAIL, ()))
        named = _check("static-analysis", scripts, ("scripts/",))
        self.assertEqual((named.status, _place(named, "Python").auxiliary), (Status.FAIL, ("scripts/",)))

    def test_test_helpers_can_be_named_without_losing_the_tests(self) -> None:
        files = {**HELPER_SCRIPTS, "tests/check.py": ""}
        files["CMakeLists.txt"] = "project(app CXX)\nenable_testing()\nadd_test(NAME t COMMAND t)\n"
        files |= _workflow(("ctest --test-dir build", None))
        del files["scripts/release.py"]
        python = _place(_check("static-analysis", files), "Python")
        self.assertEqual((python.result.status, python.auxiliary), (Status.FAIL, ("only in test code",)))
        named = _check("tests-run", files, ("test",))
        self.assertEqual(_place(named, "C++").result.status, Status.PASS, named.message)
        self.assertEqual(_place(named, "Python").result.status, Status.SKIP)

    def test_test_fixtures_configure_nothing_of_the_product(self) -> None:
        """A test fixture's manifest or tool configuration is not the product's (upstream #188)."""
        files = {
            "composer.json": json.dumps({"require": {"php": ">=8.1"}}),
            "composer.lock": "{}",
            "src/A.php": "<?php\n",
            "phpcs.xml.dist": "<ruleset/>\n",
            "tests/Fixtures/a/composer.json": json.dumps({"require": {"x/y": "1"}}),
            "tests/Fixtures/a/phpcs.xml.dist": "<ruleset/>\n",
            **_workflow(("vendor/bin/phpcs", None)),
        }
        dependencies = _check("dependency-management", files)
        self.assertNotIn("Fixtures", dependencies.message)
        formatting = _check("code-formatting", files)
        self.assertIn("phpcs.xml.dist is defined", formatting.message)
        self.assertNotIn("Fixtures", formatting.message)

    def test_an_examples_configuration_configures_nothing_of_the_product(self) -> None:
        """A tool configuration in an example directory is not the product's (upstream #188)."""
        files = {
            "composer.json": json.dumps({"require": {"php": ">=8.1"}}),
            "src/A.php": "<?php\n",
            "phpcs.xml.dist": "<ruleset/>\n",
            "examples/phpcs.xml.dist": "<ruleset/>\n",
            **_workflow(("vendor/bin/phpcs", None)),
        }
        formatting = _check("code-formatting", files)
        self.assertIn("phpcs.xml.dist is defined", formatting.message)
        self.assertNotIn("examples/", formatting.message)

    def test_an_examples_tests_are_still_tests(self) -> None:
        """An example's contents are set apart as configuration, not tests, since CI may build examples as tests."""
        files = {
            "awesome-cv.cls": "\\ProvidesClass{awesome-cv}\n",
            "examples/cv.tex": "\\documentclass{awesome-cv}\n\\begin{document}\n\\end{document}\n",
            **_workflow(("latexmk -pdf -cd examples/cv.tex", None)),
        }
        result = _check("tests-run", files)
        self.assertEqual(result.status, Status.PASS, result.message)

    def test_what_is_named_must_be_a_role_a_language_or_a_directory(self) -> None:
        with temp_project(HELPER_SCRIPTS) as root:
            for named in ("scripts", "vendored", "product", "/"):
                with self.subTest(named):
                    code, _, errors = run_cli("--auxiliary", named, str(root))
                    self.assertEqual(code, EXIT_USAGE)
                    self.assertIn(f"--auxiliary {named}: ", errors)
                    self.assertIn("a directory (with a /)", errors)

    def test_the_json_report_and_the_grid_mark_auxiliary_code(self) -> None:
        with temp_project(HELPER_SCRIPTS) as root:
            code, output, _ = run_cli("--only", "static-analysis", "--format", "json", str(root))
            self.assertEqual(code, EXIT_FAILURE)
            [report] = json_output(output, "results")
            self.assertEqual(report["status"], "FAIL")
            places = {(place["ecosystem"], place["unit"]): place for place in report["places"]}
            self.assertEqual(set(places), {("C++", "."), ("CMake", "."), ("Python", ".")})
            python = places[("Python", ".")]
            self.assertEqual((python["status"], python["auxiliary"], python["tools"]), ("FAIL", [], []))
            self.assertEqual(python["message"], "no static analyzer runs")
            arguments = ("--only", "static-analysis", "--auxiliary", "tooling", str(root))
            code, output, _ = run_cli(*arguments, "--format", "json")
            self.assertEqual(code, EXIT_FAILURE)
            [report] = json_output(output, "results")
            [python] = [place for place in report["places"] if place["ecosystem"] == "Python"]
            self.assertEqual((python["status"], python["auxiliary"]), ("FAIL", ["tooling"]))
            self.assertIn("Python (auxiliary: tooling): ", report["message"])
            code, grid, _ = run_cli(*arguments, "--format", "markdown")
            self.assertIn(f"| {MARKS[Status.FAIL]} | {MARKS[Status.FAIL]} |", grid)
            self.assertIn("| Python (auxiliary: tooling) |", grid)
            self.assertNotIn("(auxiliary) |", grid)
            code, facts, _ = run_cli(*arguments, "--facts")
            named = {"named": ["tooling"], "implied": [], "primary": [], "own": []}
            self.assertIn({"kind": "AuxiliaryCode", "origin": ".", **named}, json_output(facts, "facts"))

    def test_the_answers_say_what_named_the_code(self) -> None:
        with temp_project({**HELPER_SCRIPTS, "benchmarks/run.py": ""}) as root:
            answers = static_analysis("Python", make_context(root, auxiliary=("tooling", "benchmark")).facts)
        self.assertEqual(answers.auxiliary, {".": ("benchmark", "tooling")})
        self.assertEqual(answers.as_dict()["auxiliary"], {".": ["benchmark", "tooling"]})
        self.assertEqual(
            [(answer.unit, answer.auxiliary) for answer in answers.units], [(".", ("benchmark", "tooling"))]
        )

    def test_auxiliary_scripts_strict_mode_answers_say_what_named_them(self) -> None:
        with temp_project({**HELPER_SCRIPTS, "scripts/release.sh": "#!/bin/sh\nset -eu\n"}) as root:
            answers = strict_mode_answers("Shell", make_context(root, auxiliary=("tooling",)).facts)
        expected = {"language": "Shell", "unit": ".", "scripts": [["scripts/release.sh", ""]]}
        self.assertEqual(answers.as_dict(), {"language": "Shell", "units": [expected], "auxiliary": {".": ["tooling"]}})


class SelectorsTests(unittest.TestCase):
    def test_the_facts_names_and_listed_paths_make_the_selectors(self) -> None:
        self.assertEqual(selectors(Facts()), Selectors.parse(()))
        named = AuxiliaryCode(origin=Origin(path="."), named=("docs",), implied=("Shell",), primary=("python",))
        listed = NamedCode(origin=Origin(path="."), auxiliary=(("gen/x.py", "written by a generator"),))
        found = Selectors.parse(("docs",), ("Shell",), ("python",), ("gen/x.py",))
        self.assertEqual(selectors(Facts([named, listed])), found)

    def test_named_gives_the_name_making_code_auxiliary_the_failsafe_aside(self) -> None:
        """#714: what names code auxiliary, by its language too, even where the failsafe keeps it product; tests'
        implied labels are no name."""
        named = Selectors.parse(("python",), ("Shell",))
        sources: list[tuple[str, str | None, int]] = [("src/a.c", "C", 1), ("tools/b.py", "Python", 1)]
        kept = named.failsafe(sources, ["."])
        self.assertEqual(kept.matching("tools/b.py", "Python"), "")
        self.assertEqual((kept.named("tools/b.py", "Python"), kept.named("tools/b.py", None)), ("python", ""))
        self.assertEqual(named.matching("tests/t.sh", "Shell"), "only in test code")
        self.assertEqual(named.named("tests/t.sh", "Shell"), "")

    def test_files_are_measured_as_code_data_or_not_at_all(self) -> None:
        cases: dict[str | None, str] = {
            "Python": "code",
            "CMake": "code",
            "Jupyter": "code",
            "Dockerfile": "code",
            "JSON": "data",
        }
        cases |= {"PNG": "data", "Markdown documentation": "", "MkDocs": "", None: ""}
        self.assertEqual({language: measured_as(language) for language in cases}, cases)

    def test_the_failsafe_makes_product_what_is_a_third_of_its_kind(self) -> None:
        named = Selectors.parse(("tools/", "data/"))
        sources: list[tuple[str, str | None, int]] = [("src/a.py", "Python", 2), ("tools/b.py", "Python", 1)]
        sources += [("data/a.json", "JSON", 1)]
        sources += [("a.json", "JSON", 1), ("b.json", "JSON", 1), ("logo.png", "PNG", 1), ("README.md", None, 9)]
        found = named.failsafe(sources, ["."])
        flipped = Failsafe(origin=Origin(path="."), names=("tools/",), percent=33, kind="code")
        self.assertEqual(dict(found.product_units), {(".", "code"): flipped})
        self.assertEqual((found.matching("tools/b.py", "Python"), found.matching("data/a.json", "JSON")), ("", "data/"))
        self.assertIs(named.failsafe(sources[:1], ["."]), named)

    def test_a_unit_of_named_code_alone_is_measured_against_the_repository(self) -> None:
        sources = [("src/a.py", "Python", 4), ("tools/b.py", "Python", 1), ("gen/c.py", "Python", 3)]
        found = Selectors.parse(("tools/", "gen/")).failsafe(sources, [".", "tools", "gen"])
        self.assertEqual(
            {place: (fact.percent, fact.of_repository) for place, fact in found.product_units.items()},
            {("gen", "code"): (38, True)},
        )

    def test_the_failsafe_s_facts_make_the_same_selectors(self) -> None:
        named = Selectors.parse(("tools/",))
        flipped = Failsafe(origin=Origin(path="tools"), names=("tools/",), percent=50, kind="code")
        found = named.with_failsafe([flipped], [".", "tools"])
        self.assertEqual(
            (found.matching("tools/b.py", "Python"), found.matching("tools/b.json", "JSON")), ("", "tools/")
        )
        self.assertIs(named.with_failsafe([], ["."]), named)

    def test_an_ecosystem_s_own_code_is_its_own_in_its_languages(self) -> None:
        """A site's folder: its own languages and files of no language are its own; other code there is set apart."""
        named = Selectors.parse((), own=[("docs", "Documentation site")])
        found = [
            named.matching(path, language)
            for path, language in (
                ("docs/mkdocs.yml", "MkDocs"),
                ("docs/Makefile", None),
                ("docs/hooks.py", "Python"),
                ("src/a.py", "Python"),
            )
        ]
        self.assertEqual(found, ["", "", "Documentation site", ""])

    def test_the_failsafe_measures_a_unit_with_product_code_against_itself(self) -> None:
        """tools/ is a third of the root's code, though not of the repository's; at exactly the share, it is product."""
        sources: list[tuple[str, str | None, int]] = [("README.md", None, 9), ("src/a.py", "Python", 2)]
        sources += [("tools/b.py", "Python", 1), ("other/c.py", "Python", 9)]
        found = Selectors.parse(("tools/",)).failsafe(sources, [".", "other"])
        self.assertEqual(set(found.product_units), {(".", "code")})
        exact = [("src/a.py", "Python", 67), ("tools/b.py", "Python", 33)]
        self.assertEqual(set(Selectors.parse(("tools/",)).failsafe(exact, ["."]).product_units), {(".", "code")})

    def test_in_a_failsafe_unit_test_code_and_files_of_no_language(self) -> None:
        """The failsafe leaves test code test code; a named file of no language goes with the unit's code."""
        named = Selectors.parse(("tools/",), ("Python",))
        flipped = Failsafe(origin=Origin(path="."), names=("tools/",), percent=50, kind="code")
        found = named.with_failsafe([flipped], ["."])
        self.assertEqual(found.matching("tests/test_a.py", "Python"), TEST_CODE)
        self.assertEqual(found.matching("tools/Makefile", None), "")

    def test_a_file_s_own_name_tells_no_role(self) -> None:
        """`src/test` is a file in a source root, not a test directory, unless given as a directory."""
        named = Selectors.parse(("test",))
        self.assertEqual(
            (named.matching("src/test", "Shell"), named.matching("src/test", "Shell", directory=True)), ("", "test")
        )


class PrimaryTests(unittest.TestCase):
    """`--primary` (upstream #386): only the named languages or directories are product code; formats are unchanged."""

    def test_every_other_language_is_auxiliary(self) -> None:
        named = Selectors.parse((), primary=("c++",))
        self.assertEqual(named.matching("scripts/release.py", "Python"), "outside --primary c++")
        self.assertEqual(named.matching("src/main.cpp", "C++"), "")
        self.assertEqual(named.matching(".github/workflows/ci.yml", "YAML"), "")  # a format, and a CI folder is product

    def test_a_directory_named_primary_leaves_the_code_elsewhere_auxiliary(self) -> None:
        named = Selectors.parse((), primary=("src/",))
        self.assertEqual(named.matching("scripts/release.py", "Python"), "outside --primary src/")
        self.assertEqual(named.matching("src/app.py", "Python"), "")
        self.assertEqual(named.matching("scripts/Makefile", None), "")  # no language: not set apart
        both = Selectors.parse((), primary=("python", "src/"))
        self.assertEqual(both.matching("src/a.c", "C"), "outside --primary python --primary src/")
        self.assertEqual(both.matching("lib/a.py", "Python"), "outside --primary python --primary src/")
        self.assertEqual(both.matching("src/a.py", "Python"), "")

    def test_a_role_or_an_unknown_name_cannot_be_primary(self) -> None:
        for named in ("tooling", "Shellfish"):
            with self.subTest(named), self.assertRaises(ValueError) as refused:
                Selectors.parse((), primary=(named,))
            self.assertIn(f"--primary {named}: not a language or ecosystem", str(refused.exception))

    def test_the_other_languages_are_judged_as_auxiliary_code(self) -> None:
        result = _check("static-analysis", HELPER_SCRIPTS, primary=("c++",))
        python = _place(result, "Python")
        self.assertEqual((python.result.status, python.auxiliary), (Status.FAIL, ("outside --primary c++",)))
        self.assertIn("Python (outside --primary c++): ", result.message)

    def test_primary_and_auxiliary_together_are_a_usage_error(self) -> None:
        code, _, error = run_cli("--primary", "c++", "--auxiliary", "tooling", ".")
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("--primary and --auxiliary cannot be given together", error)


class AuxiliaryLabelTests(unittest.TestCase):
    """An auxiliary place's label, once, beside its language (upstream #549): `Python (tests only)`."""

    def test_a_language_written_only_in_code_of_a_role_is_that_role_only(self) -> None:
        self.assertEqual(auxiliary_label(("only in test code",)), "tests only")
        self.assertEqual(auxiliary_label(("only in tooling code",)), "tooling only")

    def test_what_the_options_named_is_said_as_given(self) -> None:
        self.assertEqual(auxiliary_label(("docs", "tooling")), "auxiliary: docs, tooling")
        self.assertEqual(auxiliary_label(("outside --primary c++",)), "outside --primary c++")
        # Worded like a role's label but naming none: said as given, once.
        self.assertEqual(auxiliary_label(("only in vendor",)), "only in vendor")

    def test_each_kind_is_said_once(self) -> None:
        self.assertEqual(auxiliary_label(("only in test code", "tooling")), "tests only, auxiliary: tooling")


class SelectorTests(unittest.TestCase):
    """What `--auxiliary` names, and which code it matches."""

    def test_an_ecosystem_names_every_language_of_it_whatever_the_case(self) -> None:
        named = Selectors.parse(("jvm", "PYTHON"))
        self.assertEqual(named.matching("src/A.java", "Java"), "jvm")
        self.assertEqual(named.matching("src/B.kt", "Kotlin"), "jvm")
        self.assertEqual(named.matching("src/a.c", "C"), "")
        self.assertEqual(named.matching("a.py", "Python"), "PYTHON")
        self.assertEqual(named.matching("a.rs", "Rust"), "")

    def test_a_role_is_matched_by_the_directories_a_path_is_in(self) -> None:
        named = Selectors.parse(("Tooling", "test"))
        self.assertEqual(named.matching("scripts/x.py", "Python"), "Tooling")
        self.assertEqual(named.matching("tools", None, directory=True), "Tooling")
        self.assertEqual(named.matching("tests/helpers/x.py", None), "test")
        self.assertEqual(named.matching("src/x.py", "Python"), "")

    def test_a_directory_matches_what_is_at_or_below_it(self) -> None:
        named = Selectors.parse(("ci/", "tools/legacy"))
        self.assertEqual(named.matching("ci/build.sh", None), "ci/")
        self.assertEqual(named.matching("ci", None, directory=True), "ci/")
        self.assertEqual(named.matching("tools/legacy/old.py", "Python"), "tools/legacy")
        self.assertEqual(named.matching("tools/new.py", "Python"), "")
        self.assertEqual(Selectors.parse(()).matching("scripts/x.py", "Python"), "")

    def test_a_name_that_is_nothing_known_is_refused(self) -> None:
        for named in ("scripts", "vendored", "product", "/", "Shellfish"):
            with self.subTest(named), self.assertRaises(ValueError) as refused:
                Selectors.parse((named,))
            self.assertIn(f"--auxiliary {named}: ", str(refused.exception))


class DefinitionFileTests(unittest.TestCase):
    """Which definition files inside a unit apply to it (`questions/tooling.py`)."""

    def test_a_self_test_in_a_ci_folder_tests_the_action_even_when_ci_code_is_auxiliary(self) -> None:
        files = {"action.yml": ACTION, GITHUB_WORKFLOW: SELF_TEST}
        self.assertEqual(_check("tests-run", files, ("ci",)).status, Status.PASS)

    def test_a_configuration_in_auxiliary_code_applies_only_to_that_code(self) -> None:
        """A linter configuration in a CI folder is not the product's; one in test code is the test code's."""
        action = {"action.yml": ACTION, GITHUB_WORKFLOW: f"{SELF_TEST}      - run: actionlint\n"}
        action[".github/actionlint.yaml"] = "self-hosted-runner:\n  labels: []\n"
        self.assertEqual(_check("static-analysis", action, ("ci",)).message, "actionlint runs")
        cpp = {"CMakeLists.txt": "project(a)\nadd_executable(a a.cpp)\n", "a.cpp": "int main() {}\n"}
        tests = {
            "tests/check.py": "x = 1\n",
            "tests/ruff.toml": "line-length = 100\n",
            **_workflow(("ruff check tests", None)),
        }
        python = _place(_check("static-analysis", {**cpp, **tests}, ("test",)), "Python")
        self.assertEqual(python.result.message, "ruff check (tests/ruff.toml) runs")

    def test_a_vendored_configuration_a_command_names_is_not_the_products(self) -> None:
        files = {"CMakeLists.txt": "project(a)\nadd_executable(a a.cpp)\n", "a.cpp": "int main() {}\n"}
        files["third_party/lib/.clang-tidy"] = "Checks: '*'\n"
        files |= _workflow(("clang-tidy --config-file=third_party/lib/.clang-tidy -p build a.cpp", None))
        self.assertEqual(_place(_check("static-analysis", files), "C++").result.message, "clang-tidy runs")


class TestedUnitsTests(unittest.TestCase):
    def test_a_test_unit_tests_the_unit_around_it_and_a_root_one_every_unit(self) -> None:
        py = "[project]\nname = '{}'\nversion = '0'\n"
        files = {
            "pyproject.toml": py.format("r"),
            "a.py": "x = 1\n",
            "lib/pyproject.toml": py.format("l"),
            "lib/a.py": "x = 1\n",
            "lib/tests/pyproject.toml": py.format("t"),
            "lib/tests/test_a.py": "def test_a():\n    pass\n",
            "tests/pyproject.toml": py.format("u"),
            "tests/test_b.py": "def test_b():\n    pass\n",
        }
        with temp_project(files) as root:
            units = {unit.directory: unit.tests for unit in make_context(root).facts.of(Unit)}
        self.assertEqual(units, {".": (), "lib": (), "lib/tests": ("lib",), "tests": ()})
