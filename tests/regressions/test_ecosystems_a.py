"""Expected failures for ecosystem gaps (upstream #256 to #264).

Each test asserts the behaviour the issue asks for; when the gap closes it passes unexpectedly and its decorator goes.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.core import Check, Status
from project_validator.facts import Command, Unknown
from tests.support import (
    GITHUB_WORKFLOW,
    checks_named,
    ci,
    github_action,
    github_steps,
    make_context,
    project_facts,
    run_in_layout,
    temp_project,
)

CODE_FORMATTING, COMPILER_WARNINGS, PLATFORM_MATRIX, SANITIZERS, SECURITY_SCANNING, STATIC_ANALYSIS, TESTS_RUN = (
    checks_named(
        "code-formatting",
        "compiler-warnings",
        "platform-matrix",
        "sanitizers",
        "security-scanning",
        "static-analysis",
        "tests-run",
    )
)
CI = "ubuntu-latest"
# A case: the layout, the check, and the files added to the layout's.
Case = tuple[str, Check, dict[str, str]]


def _workflow(document: dict[str, object]) -> dict[str, str]:
    """A GitHub workflow whose whole content is `document`."""
    return {GITHUB_WORKFLOW: json.dumps(document)}


def _gitlab(*lines: str, image: str | None = None) -> dict[str, str]:
    """A GitLab CI job that runs `lines`, in `image` if given."""
    job: dict[str, object] = {"script": list(lines)}
    if image is not None:
        job["image"] = image
    return {".gitlab-ci.yml": json.dumps({"check": job})}


def _all_pass(test: unittest.TestCase, cases: Mapping[str, Case]) -> None:
    """Each case passes its check in its layout."""
    for name, (layout, check, files) in cases.items():
        with test.subTest(case=name):
            result = run_in_layout(test, layout, check, files)
            test.assertEqual(result.status, Status.PASS, result)


# --- R (#256) --------------------------------------------------------------------------------------------------------

R_PACKAGE = "R package"
CHECK_R_PACKAGE = github_action("r-lib/actions/check-r-package@v2")
# r-lib's pr-commands.yaml: styler runs only on a `/style` pull request comment.
STYLE_ON_COMMENT: dict[str, object] = {
    "on": {"issue_comment": {"types": ["created"]}},
    "jobs": {
        "style": {
            "runs-on": CI,
            "if": "${{ github.event.issue.pull_request && startsWith(github.event.comment.body, '/style') }}",
            "steps": [{"run": "Rscript -e 'styler::style_pkg()'"}, {"run": "git commit -am 'Style'"}],
        }
    },
}


class RTests(unittest.TestCase):
    def test_check_runs_the_tests_r_scripts(self) -> None:
        """`R CMD check` runs every `tests/*.R` script, so they are tests (data.table)."""
        files = {"tests/main.R": "stopifnot(total(c(1, 2)) == 3)\n", **CHECK_R_PACKAGE}
        result = run_in_layout(self, R_PACKAGE, TESTS_RUN, files)
        self.assertEqual(result.status, Status.PASS, result)

    def test_sanitizer_images_sanitize(self) -> None:
        """A job in a `rocker/r-devel-san` or `r-devel-<compiler>-san` image runs under ASan and UBSan (data.table)."""
        for image in ("rocker/r-devel-san", "registry.gitlab.com/rdatatable/dockerfiles/r-devel-clang-san"):
            files = {"src/shop.c": "", **_gitlab("R CMD build .", "R CMD check shop_0.1.0.tar.gz", image=image)}
            _all_pass(self, {image: (R_PACKAGE, SANITIZERS, files)})
        # The plain image has no sanitizers; the UBSan image has UBSan alone.
        for image, status in (("rocker/r-devel", Status.FAIL), ("rocker/r-devel-ubsan-clang", Status.WARN)):
            with self.subTest(image=image):
                plain = {"src/shop.c": "", **_gitlab("R CMD check .", image=image)}
                result = run_in_layout(self, R_PACKAGE, SANITIZERS, plain)
                self.assertEqual(result.status, status, result)
                self.assertIn("AddressSanitizer", result.message)

    def test_a_comment_job_enforces_nothing(self) -> None:
        """styler in an `issue_comment` job gates no push (testthat)."""
        result = run_in_layout(self, R_PACKAGE, CODE_FORMATTING, _workflow(STYLE_ON_COMMENT))
        self.assertNotEqual(result.status, Status.PASS, result)


# --- Ruby (#257) -----------------------------------------------------------------------------------------------------

BUNDLER = "Bundler Ruby"
MINITEST = {
    "test/test_shop.rb": 'require "minitest/autorun"\n\nclass ShopTest < Minitest::Test\n'
    "  def test_adds = assert_equal(3, 1 + 2)\nend\n"
}
# fluentd's Rakefile: the test task runs Ruby with warnings on.
WARNING_TASK = {"Rakefile": 'require "rake/testtask"\n\nRake::TestTask.new(:test) do |t|\n  t.warning = true\nend\n'}
# puma's test/runner: its own Minitest runner script.
RUNNER = {
    "test/runner": '#!/usr/bin/env ruby\nrequire "minitest/autorun"\n'
    'Dir["test/test_*.rb"].each { |f| require_relative f }\n'
}
FEATURE = {"features/shop.feature": "Feature: totals\n  Scenario: adds\n    Then the total of 1 and 2 is 3\n"}


class RubyTests(unittest.TestCase):
    def test_rakefile_warnings_count_and_ruby_runs_a_test_file(self) -> None:
        """`warning = true` in a `Rake::TestTask` run by CI sets Ruby warnings (fluentd); `ruby test/x.rb` runs Minitest
        (fzf)."""
        _all_pass(
            self,
            {
                "warning = true": (
                    BUNDLER,
                    COMPILER_WARNINGS,
                    {**WARNING_TASK, **MINITEST, **ci("bundle exec rake test", "bundle exec rubocop")},
                ),
                "ruby test/*.rb": (BUNDLER, TESTS_RUN, {**MINITEST, **ci("ruby test/test_shop.rb --verbose")}),
            },
        )

    def test_cucumber_features_are_tests_cucumber_runs(self) -> None:
        """Cucumber features under `features/` are tests that `cucumber` runs (rspec); elsewhere they are not."""
        _all_pass(self, {"cucumber": (BUNDLER, TESTS_RUN, {**FEATURE, **ci("bundle exec cucumber")})})
        stray = {"docs/shop.feature": FEATURE["features/shop.feature"], **ci("bundle exec cucumber")}
        result = run_in_layout(self, BUNDLER, TESTS_RUN, stray)
        self.assertEqual(result.status, Status.FAIL, result)

    def test_a_runner_script_runs_the_tests(self) -> None:
        """A runner script that requires minitest/autorun runs Minitest (puma)."""
        _all_pass(self, {"test/runner": (BUNDLER, TESTS_RUN, {**RUNNER, **MINITEST, **ci("test/runner --verbose")})})


# --- Dart (#258) -----------------------------------------------------------------------------------------------------

DART_PACKAGE = "Dart package"
FLUTTER_APPLICATION = "Flutter application"
STRICT_MODES = (
    "analyzer:\n  language:\n    strict-casts: true\n    strict-inference: true\n    strict-raw-types: true\n"
)
LINT_OPTIONS = {
    # dart-lang/http: the team lint set, which includes lints/recommended.
    "team lints": "include: package:dart_flutter_team_lints/analysis_options.yaml\n" + STRICT_MODES,
    # felangel/bloc's packages: the Dart 3 list form of `include:`.
    "list include": "include:\n  - package:lints/recommended.yaml\n",
    # felangel/bloc's root: no include, the rules spelled out.
    "explicit rules": STRICT_MODES + "linter:\n  rules:\n    - always_declare_return_types\n    - avoid_print\n",
}
INTEGRATION_TEST = {
    "example/integration_test/client_test.dart": "import 'package:flutter_test/flutter_test.dart';\n\n"
    "void main() {\n  testWidgets('gets', (tester) async {});\n}\n"
}
EMULATOR_SCRIPT = github_action(
    "reactivecircus/android-emulator-runner@v2", script="cd example && flutter test integration_test/"
)


class DartTests(unittest.TestCase):
    def test_every_include_form_is_a_lint_set_and_integration_tests_are_tests(self) -> None:
        """A lint set counts however it is included (http, bloc); integration tests run by `flutter test`, in an
        emulator action or not, are tests (http)."""
        analysed = {
            name: (
                DART_PACKAGE,
                COMPILER_WARNINGS,
                {"analysis_options.yaml": options, **ci("dart analyze --fatal-infos")},
            )
            for name, options in LINT_OPTIONS.items()
        }
        tested: dict[str, Case] = {
            "emulator script": (FLUTTER_APPLICATION, TESTS_RUN, {**INTEGRATION_TEST, **EMULATOR_SCRIPT}),
            "flutter test": (
                FLUTTER_APPLICATION,
                TESTS_RUN,
                {**INTEGRATION_TEST, **ci("cd example && flutter test integration_test/")},
            ),
        }
        _all_pass(self, {**analysed, **tested})

    def test_an_emulator_scripts_cd_holds_to_its_lines_end(self) -> None:
        """Each line of the emulator's script runs in its own shell, so a `cd` does not carry to the next line."""
        script = "cd example && flutter build apk\nflutter test integration_test/"
        files = {**INTEGRATION_TEST, **github_action("reactivecircus/android-emulator-runner@v2", script=script)}
        result = run_in_layout(self, FLUTTER_APPLICATION, TESTS_RUN, files)
        self.assertEqual(result.status, Status.FAIL, result)


# --- Go (#259) -------------------------------------------------------------------------------------------------------

GO_TEST_FILE = {"app_test.go": 'package app\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) { t.Helper() }\n'}


class GoTests(unittest.TestCase):
    def test_richgo_test_is_go_test(self) -> None:
        """`richgo test` is `go test`, run directly or through a Makefile target (cobra)."""
        _all_pass(
            self,
            {
                "direct": ("Go module", TESTS_RUN, {**GO_TEST_FILE, **ci("richgo test -v ./...")}),
                "make richtest": (
                    "Go module",
                    TESTS_RUN,
                    {**GO_TEST_FILE, "Makefile": "richtest:\n\trichgo test -v ./...\n", **ci("make richtest")},
                ),
            },
        )


class MoleculeVerifierTests(unittest.TestCase):
    def test_molecule_runs_its_scenarios_testinfra_tests(self) -> None:
        """`molecule test` runs a scenario's testinfra tests (kubespray); the default verifier runs none."""
        testinfra = {"molecule/default/molecule.yml": SCENARIO_TEXT + "verifier:\n  name: testinfra\n"}
        result = run_in_layout(self, ANSIBLE_PLAYBOOK, TESTS_RUN, {**testinfra, **VERIFIER, **ci("molecule test")})
        self.assertEqual(result.status, Status.PASS, result)
        # A molecule.yml outside molecule/<scenario>/ is no scenario.
        stray = {"docs/molecule.yml": "verifier:\n  name: testinfra\n"}
        result = run_in_layout(
            self, ANSIBLE_PLAYBOOK, TESTS_RUN, {**SCENARIO, **stray, **VERIFIER, **ci("molecule test")}
        )
        self.assertEqual(result.status, Status.FAIL, result)  # the Python tests, auxiliary code, are not run (#934)
        self.assertNotIn("testinfra", result.message)  # a Python project is not told to adopt molecule


class AntsibullNoxTests(unittest.TestCase):
    def test_antsibull_nox_sessions_run_ansible_test(self) -> None:
        """antsibull-nox's sessions run ansible-test (community.general)."""
        result = run_in_layout(self, ANSIBLE_PLAYBOOK, TESTS_RUN, {**COLLECTION, **_workflow(NOX_WORKFLOW)})
        self.assertEqual(result.status, Status.PASS, result)

    def test_antsibull_nox_runs_the_lints_its_lint_session_switches_on_and_the_sessions_named(self) -> None:
        """antsibull-nox's lint session runs ruff, yamllint and mypy; `nox -e` runs the sessions named; the reusable
        workflow is known (community.general)."""
        lint = (
            '[sessions.lint]\nrun_ruff_check = true\nrun_yamllint = true\nrun_mypy = true\nmypy_config = ".mypy.ini"\n'
        )
        configured = {**COLLECTION, "antsibull-nox.toml": lint + "[sessions.ansible_test_units]\n"}
        facts = project_facts({**configured, **_workflow(NOX_WORKFLOW)})
        commands = [command.argv for command in facts.of(Command) if command.via]
        self.assertEqual(
            commands,
            [
                ("ansible-test", "units"),
                ("ruff", "check", "."),
                ("yamllint", "."),
                ("mypy", "--config-file", ".mypy.ini"),
            ],
        )
        self.assertEqual([unknown.subject for unknown in facts.of(Unknown)], [])
        named = project_facts({**configured, **ci("nox -e ansible-test-units")})
        self.assertEqual([command.argv for command in named.of(Command) if command.via], [("ansible-test", "units")])


# --- Docker (#260) ---------------------------------------------------------------------------------------------------

HADOLINT_HOOK = {
    ".pre-commit-config.yaml": "repos:\n  - repo: https://github.com/hadolint/hadolint\n    rev: v2.12.0\n"
    "    hooks:\n      - id: hadolint-docker\n",
    ".hadolint.yaml": "ignored: [DL3018]\n",
}


class DockerTests(unittest.TestCase):
    def test_the_hadolint_docker_hook_runs_hadolint(self) -> None:
        """hadolint's `hadolint-docker` pre-commit hook runs hadolint (jupyter/docker-stacks)."""
        files = {**HADOLINT_HOOK, **ci("pre-commit run --all-files")}
        with self.subTest(check=STATIC_ANALYSIS.name):
            result = run_in_layout(self, "Dockerfile", STATIC_ANALYSIS, files)
            self.assertEqual((result.status, result.message), (Status.PASS, "hadolint (.hadolint.yaml) runs"))
        _all_pass(self, {SECURITY_SCANNING.name: ("Dockerfile", SECURITY_SCANNING, files)})


# --- Ansible and Kubernetes (#261) -----------------------------------------------------------------------------------

ANSIBLE_PLAYBOOK = "Ansible playbook"
KUBERNETES_MANIFESTS = "Kubernetes manifests"
UNITTESTS = {
    "charts/shop/Chart.yaml": "apiVersion: v2\nname: shop\nversion: 0.1.0\n",
    "charts/shop/unittests/deployment_test.yaml": "suite: deployment\ntests:\n  - it: runs\n    asserts: []\n",
}
# prometheus-community/helm-charts: chart-testing runs helm-unittest on every changed chart.
CT_CONFIG = {"ct.yaml": "additional-commands:\n  - helm unittest --strict --file 'unittests/**/*.yaml' {{ .Path }}\n"}
SCENARIO_TEXT = "driver:\n  name: docker\nplatforms:\n  - name: debian\n"
SCENARIO = {"molecule/default/molecule.yml": SCENARIO_TEXT}
# kubespray: molecule's verify stage runs the scenario's testinfra tests.
VERIFIER = {
    "molecule/default/tests/test_default.py": "def test_docker_runs(host):\n"
    "    assert host.service('docker').is_running\n"
}
COLLECTION = {
    "galaxy.yml": "namespace: shop\nname: web\nversion: 1.0.0\n",
    "antsibull-nox.toml": "[sessions.ansible_test_integration]\n",
    "tests/integration/targets/shop/tasks/main.yml": "- name: Check\n  ansible.builtin.ping:\n",
}
# community.general: all CI is antsibull-nox's reusable workflow, driven by the repository's configuration.
NOX_WORKFLOW: dict[str, object] = {
    "jobs": {"nox": {"uses": "ansible-community/antsibull-nox/.github/workflows/reusable-nox-matrix.yml@main"}}
}


class AnsibleKubernetesTests(unittest.TestCase):
    def test_helm_unittest_suites_are_tests_run(self) -> None:
        """`charts/*/unittests/*_test.yaml` run by `helm unittest` or chart-testing are tests (helm-charts)."""
        _all_pass(
            self,
            {
                "ct additional-commands": (
                    KUBERNETES_MANIFESTS,
                    TESTS_RUN,
                    {**UNITTESTS, **CT_CONFIG, **ci("ct lint --config ct.yaml")},
                ),
                "unittests directory": (
                    KUBERNETES_MANIFESTS,
                    TESTS_RUN,
                    {**UNITTESTS, **ci("helm unittest charts/shop")},
                ),
            },
        )

    def test_a_script_of_each_chart_that_chart_testing_runs_is_not_missing(self) -> None:
        """`{{ .Path }}` in chart-testing commands is each chart, so `{{ .Path }}/ci/lint.sh` is not missing."""
        guarded = "sh -ec \"if [ -f '{{ .Path }}/ci/lint.sh' ]; then bash '{{ .Path }}/ci/lint.sh'; fi\""
        files = {
            **UNITTESTS,
            "ct.yaml": f"additional-commands:\n  - {json.dumps(guarded)}\n",
            **ci("ct lint --config ct.yaml"),
        }
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertEqual([unknown.subject for unknown in facts.of(Unknown) if "script" in unknown.subject], [])


# --- Terraform (#262) ------------------------------------------------------------------------------------------------

TERRAFORM = "Terraform configuration"
# terraform-aws-modules: an action tests the min and max Terraform of `required_version`.
MIN_MAX_WORKFLOW: dict[str, object] = {
    "jobs": {
        "min": {
            "runs-on": CI,
            "steps": [
                {"id": "minMax", "uses": "clowdhaus/terraform-min-max@v1"},
                {
                    "uses": "hashicorp/setup-terraform@v3",
                    "with": {"terraform_version": "${{ steps.minMax.outputs.minVersion }}"},
                },
                {"run": "terraform validate"},
            ],
        },
        "max": {
            "runs-on": CI,
            "steps": [
                {"id": "minMax", "uses": "clowdhaus/terraform-min-max@v1"},
                {
                    "uses": "clowdhaus/terraform-composite-actions/pre-commit@v1.14.0",
                    "with": {"terraform-version": "${{ steps.minMax.outputs.maxVersion }}"},
                },
            ],
        },
    }
}


def _chdir_pipeline(cli: str) -> dict[str, str]:
    """kubespray's GitLab jobs: `-chdir=<dir>` before the subcommand."""
    return _gitlab(
        f'{cli} -chdir="infra" init', f'{cli} -chdir="infra" validate', f"{cli} -chdir=infra fmt -check -diff"
    )


class TerraformTests(unittest.TestCase):
    def test_chdir_before_the_subcommand_and_templates_are_read(self) -> None:
        """`tofu -chdir=dir validate` and `fmt -check` count (kubespray); `.tftpl` and `.tpl` are templates."""
        _all_pass(
            self,
            {
                f"{cli} {check.name}": (TERRAFORM, check, {"infra/main.tf": "", **_chdir_pipeline(cli)})
                for cli in ("tofu", "terraform")
                for check in (CODE_FORMATTING, STATIC_ANALYSIS)
            },
        )
        with (
            self.subTest(case="templates"),
            temp_project({"main.tf": "", "templates/init.tftpl": "", "templates/user_data.tpl": ""}) as root,
        ):
            self.assertEqual(make_context(root).structure.unrecognised_suffixes, ())

    def test_terraform_min_max_versions_are_two_versions(self) -> None:
        """terraform-min-max's `minVersion` and `maxVersion` outputs are two Terraform versions (terraform-aws-vpc)."""
        result = run_in_layout(self, TERRAFORM, PLATFORM_MATRIX, _workflow(MIN_MAX_WORKFLOW))
        self.assertIn("2 Terraform versions (latest required_version, oldest required_version)", result.message)


# --- Typst (#263) ----------------------------------------------------------------------------------------------------

TYTANIC_TEST = {"tests/total/test.typ": '#import "/main.typ": total\n#assert.eq(total((1, 2)), 3)\n'}
# touying: typstyle through its action, then the job fails on the diff.
TYPSTYLE_ACTION = github_steps("uses: typstyle-rs/typstyle-action@v1", "run: git diff --exit-code")


class TypstTests(unittest.TestCase):
    def test_tytanic_runs_the_tests_and_the_typstyle_action_formats(self) -> None:
        """`tt run` (tytanic) runs the tests (cetz); typstyle's action then `git diff --exit-code` enforces formatting
        (touying)."""
        _all_pass(
            self,
            {
                "tt run": ("Typst document", TESTS_RUN, {**TYTANIC_TEST, **ci("tt run")}),
                "typstyle action": ("Typst document", CODE_FORMATTING, TYPSTYLE_ACTION),
            },
        )


# --- BEAM (#264) -----------------------------------------------------------------------------------------------------

GLEAM = {
    "gleam.toml": 'name = "shop"\nversion = "1.0.0"\ntarget = "erlang"\n',
    "src/shop.gleam": "pub fn total(prices: List(Int)) -> Int {\n  prices |> list.fold(0, fn(a, b) { a + b })\n}\n",
    "test/shop_test.gleam": "import gleeunit\n\npub fn main() {\n  gleeunit.main()\n}\n",
}
# cowboy: erlang.mk is the build system; it generates rebar.config for Hex.
ERLANG_MK = {
    "Makefile": "PROJECT = shop\nPROJECT_VERSION = 1.0.0\nDEPS = cowlib\n"
    "dep_cowlib = git https://github.com/ninenines/cowlib 2.22.0\n\ninclude erlang.mk\n",
    "erlang.mk": "# Copyright (c) Loïc Hoguin\nERLC_OPTS ?= -Werror +debug_info +warn_export_vars\n",
    "rebar.config": '{deps, [{cowlib, "2.22.0"}]}.\n',
    "src/shop.erl": "-module(shop).\n",
}
# ecto: the integration tests run through an Earthly target.
EARTHLY = {
    "mix.exs": "defmodule Shop.MixProject do\n  use Mix.Project\nend\n",
    "test/shop_test.exs": 'defmodule ShopTest do\n  use ExUnit.Case\n  test "adds" do\n  end\nend\n',
    "Earthfile": "VERSION 0.8\nFROM elixir:1.17\n\nintegration-test:\n    COPY . .\n    RUN mix test\n",
    **ci("earthly -P --ci +integration-test"),
}


class BeamTests(unittest.TestCase):
    def test_gleam_is_a_language_erlang_mk_a_build_system_and_earthly_targets_are_read(self) -> None:
        """`gleam test` runs a Gleam project's tests (stdlib); erlang.mk, not its generated rebar.config, is the build
        system (cowboy); an Earthly target is read or unknown (ecto)."""
        with (
            self.subTest(case="gleam"),
            temp_project({**GLEAM, **ci("gleam test", "gleam format --check src test")}) as root,
        ):
            context = make_context(root)
            self.assertIn("Gleam", context.structure.languages)
            self.assertNotIn(".gleam", dict(context.structure.unrecognised_suffixes))
            self.assertEqual(TESTS_RUN.run(context).status, Status.PASS)
            self.assertEqual(CODE_FORMATTING.run(context).status, Status.PASS)
        with self.subTest(case="erlang.mk"), temp_project(ERLANG_MK) as root:
            self.assertEqual(make_context(root).structure.build_systems, frozenset({"erlang.mk"}))
        with self.subTest(case="earthly"):
            facts = project_facts(EARTHLY)
            expanded = [command.argv for command in facts.of(Command) if command.via]
            unknowns = [(unknown.subject, unknown.reason) for unknown in facts.of(Unknown)]
            self.assertTrue(
                ("mix", "test") in expanded or any("earthly" in f"{subject} {reason}" for subject, reason in unknowns),
                (expanded, unknowns),
            )
