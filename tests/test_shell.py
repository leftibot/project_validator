"""The Shell profile's rules, judged by the generic checks in the shell scripts and PowerShell module layouts."""

from __future__ import annotations

import unittest

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.coverage import coverage
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Check, Result, Status
from project_validator.ecosystems.shell import SHELL_ECOSYSTEM
from project_validator.ecosystems.shell.strict import StrictMode
from project_validator.ecosystems.shell.tools import PESTER_SETTINGS
from project_validator.facts import Command, Facts, Setting, resolved
from project_validator.facts.structure import Unit
from project_validator.runner import run_check
from tests.support import ci, github_job, github_steps, make_context, run_in_layout, temp_project, uses

SCRIPTS, MODULE = "Shell scripts", "PowerShell module"
BATS = {"tests/shop.bats": '@test "sums the prices" {\n  run total 1 2\n  [ "$output" = "3" ]\n}\n'}
SPEC = {"spec/shop_spec.sh": "Describe 'total'\n  It 'sums the prices'\n    When call total 1 2\n  End\nEnd\n"}
SHUNIT2 = {"tests/shop_test.sh": 'testTotal() {\n  assertEquals 3 "$(total 1 2)"\n}\n. shunit2\n'}
PESTER = {
    "tests/Shop.Tests.ps1": "Describe 'Get-Total' {\n    It 'sums the prices' {\n        1 | Should -Be 1\n    }\n}\n"
}
PESTER_CONFIGURED = "$configuration = New-PesterConfiguration\n$configuration.CodeCoverage.Enabled = $true\n"


def _windows(*steps: str) -> dict[str, str]:
    """A Windows job: its steps run in PowerShell."""
    return github_job("windows-latest", *steps)


def _coverage_setting(text: str) -> object:
    found = [setting for setting in PESTER_SETTINGS.read("build.ps1", text) if isinstance(setting, Setting)]
    return found[0].value if found else None


class RecognitionTests(unittest.TestCase):
    def test_scripts_modules_and_the_shebang_of_a_script_without_a_suffix(self) -> None:
        cases: tuple[tuple[dict[str, str], set[str]], ...] = (
            ({"src/shop.sh": "", "src/Shop.psm1": "", "Shop.psd1": "@{}\n"}, {"Shell", "PowerShell"}),
            ({"bin/shop": "#!/usr/bin/env bash\necho hi\n"}, {"Shell"}),
            ({"bin/shop": "#!/bin/sh\necho hi\n"}, {"Shell"}),
            ({"bin/shop": "#!/usr/bin/env pwsh\nWrite-Host hi\n"}, {"PowerShell"}),
            ({"bin/shop": "#!/usr/bin/env python3\nprint('hi')\n"}, {"Python"}),
            # linuxserver/docker-baseimage-alpine's s6 service scripts run bash through s6's with-contenv (#489).
            (
                {"root/etc/s6-overlay/s6-rc.d/svc-cron/run": "#!/usr/bin/with-contenv bash\n# shellcheck shell=bash\n"},
                {"Shell"},
            ),
            ({"bin/shop": "#!/usr/bin/env -S bash -e\necho hi\n"}, {"Shell"}),
            ({"bin/shop": "#!/usr/bin/env -i bash\necho hi\n"}, {"Shell"}),
            ({"tests/shop.bats": '@test "x" { true; }\n'}, {"Shell"}),
            # zsh is a language of its own (#881).
            ({"shop.zsh": "", "shop.zsh-theme": "", "tests/shop.zunit": ""}, {"Zsh"}),
            ({"bin/shop": "#!/usr/bin/env zsh\necho hi\n"}, {"Zsh"}),
        )
        for files, languages in cases:
            with self.subTest(files=files), temp_project(files) as root:
                structure = make_context(root).structure
                self.assertEqual(structure.languages, frozenset(languages))
                self.assertEqual(structure.unrecognised_suffixes, ())

    def test_a_script_without_a_suffix_is_its_directorys_unit(self) -> None:
        """A suffix-less script in a subdirectory unit is that unit's Shell, and a root of only README.md has no
        language (#283). A generated `gradlew` is vendored (#483)."""
        files = {
            "README.md": "# Moved\n",
            "MovedToCodeberg/build.gradle": "plugins { id 'java' }\n",
            "MovedToCodeberg/release": "#!/bin/sh\nexec java -jar build/libs/docbook.jar\n",
            "MovedToCodeberg/src/main/java/A.java": "class A {}\n",
        }
        with temp_project(files) as root:
            units = {unit.directory: unit.languages for unit in make_context(root).facts.of(Unit)}
        self.assertEqual(units.get("."), frozenset(), units)
        self.assertIn("Shell", units["MovedToCodeberg"])

    def test_ci_usage(self) -> None:
        used = (
            "shellcheck src/shop.sh",
            "bats tests",
            "kcov --include-path=src coverage bats tests",
            "bash scripts/check.sh",
            "uses: ludeeus/action-shellcheck@v2",
            "Invoke-Pester -Path tests",
            "pwsh -File build.ps1",
        )
        for text in used:
            with self.subTest(text=text):
                self.assertTrue(uses(SHELL_ECOSYSTEM, text))
        for text in ("npm test", "cargo test", "make check"):
            with self.subTest(text=text):
                self.assertFalse(uses(SHELL_ECOSYSTEM, text))


class ShellTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_in_layout(self, SCRIPTS, selected, files)

    def test_bats_shellspec_and_shunit2_run_their_tests(self) -> None:
        cases = (
            ({**BATS, **ci("bats tests")}, Status.PASS),
            ({**SPEC, **ci("shellspec")}, Status.PASS),
            ({**SHUNIT2, **ci("./tests/shop_test.sh")}, Status.PASS),
            ({**SHUNIT2, **ci("bash tests/shop_test.sh")}, Status.PASS),
            ({**SHUNIT2, **ci("shunit2 tests/shop_test.sh")}, Status.PASS),
            ({**BATS, **ci("shellcheck src/shop.sh")}, Status.FAIL),
            (ci("bats tests"), Status.FAIL),
        )
        for files, status in cases:
            with self.subTest(files=files):
                self.assertEqual(self._run(tests_run, files).status, status)

    def test_kcov_reports_lines_without_a_threshold_and_runs_the_tests_under_it(self) -> None:
        for files in (ci("kcov --include-path=src coverage bats tests"), ci("shellspec --kcov")):
            with self.subTest(files=files):
                result = self._run(coverage, files)
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn("line coverage is reported with kcov, but no threshold fails CI", result.message)
        self.assertEqual(self._run(tests_run, {**BATS, **ci("kcov coverage bats tests")}).status, Status.PASS)
        self.assertEqual(self._run(coverage, ci("bats tests")).status, Status.FAIL)

    def test_shfmt_checks_with_diff_or_list_and_reads_editorconfig(self) -> None:
        for line in ("shfmt -d .", "shfmt -l src", "shfmt --diff src bin", "shfmt -i 2 -d ."):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)), Result.passed("CI enforces the shfmt style"))
        styled = {".editorconfig": "[*.sh]\nindent_style = space\n", **ci("shfmt -d .")}
        self.assertEqual(self._run(code_formatting, styled).message, ".editorconfig is defined and CI runs shfmt")
        for line in ("shfmt -w .", "shfmt ."):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)).status, Status.FAIL)

    def test_shellcheck_is_the_errors_and_the_analyzer(self) -> None:
        for files in (ci("shellcheck src/*.sh"), github_steps("uses: ludeeus/action-shellcheck@v2")):
            with self.subTest(files=files):
                self.assertEqual(
                    self._run(warnings_as_errors, files),
                    Result.passed("warnings are treated as errors with shellcheck, which fails on any finding"),
                )
                self.assertEqual(self._run(static_analysis, files), Result.passed("shellcheck runs"))
        configured = {".shellcheckrc": "shell=bash\n", **ci("shellcheck src/shop.sh")}
        self.assertEqual(self._run(static_analysis, configured), Result.passed("shellcheck (.shellcheckrc) runs"))
        for selected in (warnings_as_errors, static_analysis):
            with self.subTest(check=selected.name):
                self.assertEqual(self._run(selected, ci("bats tests")).status, Status.FAIL)


ZSH_PLUGIN = {
    "shop.plugin.zsh": "#!/usr/bin/env zsh\nset -euo pipefail\nprint hi\n",
    "tests/shop.zunit": "#!/usr/bin/env zunit\n@test 'prints' {\n  run print hi\n  assert $state equals 0\n}\n",
}


class ZshTests(unittest.TestCase):
    """#881, docs/rules.md section 8: shellcheck cannot read zsh, so zsh is not asked `static-analysis` or
    `warnings-as-errors`; zunit tests, `code-formatting` and strict mode are asked."""

    def _zsh(self, selected: Check, *steps: str) -> Result:
        with temp_project({**ZSH_PLUGIN, **github_job("ubuntu-latest", *steps)}) as root:
            result = run_check(selected, make_context(root))
        return next((place.result for place in result.places if place.ecosystem == "Zsh"), result)

    def test_no_tool_reads_zsh_for_analysis_or_warnings_as_errors(self) -> None:
        for selected in (static_analysis, warnings_as_errors):
            with self.subTest(check=selected.name):
                self.assertIs(self._zsh(selected, "shellcheck *.zsh").status, Status.SKIP)

    def test_zunit_tests_shfmt_and_strict_mode_are_asked(self) -> None:
        self.assertIs(self._zsh(tests_run, "zunit").status, Status.PASS)
        self.assertIs(self._zsh(tests_run, "echo hi").status, Status.FAIL)
        self.assertIs(self._zsh(code_formatting, "shfmt -d .").status, Status.PASS)
        self.assertIs(self._zsh(code_formatting, "echo hi").status, Status.FAIL)
        self.assertIs(self._zsh(compiler_warnings, "echo hi").status, Status.PASS)


class PowerShellTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_in_layout(self, MODULE, selected, files)

    def test_pester_runs_the_tests(self) -> None:
        for line in ("Invoke-Pester -Path tests", "invoke-pester", "Invoke-Pester -CI"):
            with self.subTest(line=line):
                self.assertEqual(self._run(tests_run, {**PESTER, **_windows(line)}).status, Status.PASS)
        self.assertEqual(self._run(tests_run, {**PESTER, **_windows("Install-Module Pester")}).status, Status.FAIL)
        self.assertEqual(self._run(tests_run, _windows("Invoke-Pester")).status, Status.FAIL)

    def test_pester_counts_statements_when_code_coverage_is_on_but_no_threshold_fails_ci(self) -> None:
        configured = {"build.ps1": f"{PESTER_CONFIGURED}Invoke-Pester -Configuration $configuration\n"}
        cases = (
            _windows("Invoke-Pester -Path tests -CodeCoverage src/Shop.psm1"),
            _windows("Invoke-Pester -CI"),
            {**configured, **_windows("Invoke-Pester -Configuration $configuration")},
        )
        for files in cases:
            with self.subTest(files=files):
                result = self._run(coverage, files)
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn("statement coverage is reported with Pester, but no threshold fails CI", result.message)
        self.assertEqual(self._run(coverage, _windows("Invoke-Pester -Path tests")).status, Status.FAIL)

    def test_the_code_coverage_setting_is_read_from_scripts(self) -> None:
        self.assertIs(_coverage_setting(PESTER_CONFIGURED), True)
        self.assertIs(
            _coverage_setting("$c = New-PesterConfiguration @{ CodeCoverage = @{ Enabled = $true } }\n"), True
        )
        self.assertIsNone(_coverage_setting("$configuration = New-PesterConfiguration\nInvoke-Pester\n"))

    def test_psscriptanalyzer_is_the_analyzer_and_enableexit_makes_findings_errors(self) -> None:
        for files in (
            _windows("Invoke-ScriptAnalyzer -Path . -Recurse"),
            github_steps("uses: microsoft/psscriptanalyzer-action@v1.1"),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(static_analysis, files), Result.passed("PSScriptAnalyzer runs"))
                self.assertEqual(self._run(warnings_as_errors, files).status, Status.FAIL)
        configured = {"PSScriptAnalyzerSettings.psd1": "@{}\n", **_windows("Invoke-ScriptAnalyzer -Path . -Recurse")}
        self.assertEqual(
            self._run(static_analysis, configured),
            Result.passed("PSScriptAnalyzer (PSScriptAnalyzerSettings.psd1) runs"),
        )
        strict = _windows("Invoke-ScriptAnalyzer -Path . -Recurse -EnableExit")
        self.assertEqual(
            self._run(warnings_as_errors, strict),
            Result.passed("warnings are treated as errors with Invoke-ScriptAnalyzer -EnableExit"),
        )
        self.assertEqual(self._run(static_analysis, _windows("Invoke-Pester")).status, Status.FAIL)


# pi-hole's test/run.sh (upstream #482), cut down: CI runs `DISTRO=debian_12 bash test/run.sh`, which picks docker or
# podman, builds the test image from the checkout, and runs bats in a container of it.
PI_HOLE = {
    "test/run.sh": """#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

if command -v docker &>/dev/null && docker info &>/dev/null; then
    RUNTIME="docker"
elif command -v podman &>/dev/null && podman info &>/dev/null; then
    RUNTIME="podman"
else
    echo "Error: Neither Docker nor Podman is installed and functional."
    exit 1
fi

SUITE_1=(
    test_utils.bats
)
IMAGE_TAG="pihole_test:${DISTRO}"

"${RUNTIME}" buildx build --load -f "_${DISTRO}.Dockerfile" -t "${IMAGE_TAG}" ../

BATS_FLAGS=("--formatter" "tap")

run_suite() {
    local label="$1"; shift
    local files=("$@")

    printf '\\n=== Suite: %s ===\\n' "${label}"

    "${RUNTIME}" run --rm -t "${IMAGE_TAG}" \\
        bash -euo pipefail -c '
            cd /etc/.pihole/test
            exec libs/bats/bin/bats "$@"
        ' bash "${BATS_FLAGS[@]}" "${files[@]}"
}

rc=0
run_suite "mock and function tests" "${SUITE_1[@]}" || rc=$?
exit ${rc}
""",
    "test/_debian_12.Dockerfile": "FROM buildpack-deps:bookworm-scm\nADD . /etc/.pihole\n",
    "test/test_utils.bats": '@test "x" {\n  true\n}\n',
    "gravity.sh": "#!/usr/bin/env bash\necho gravity\n",
}


class StrictModeTests(unittest.TestCase):
    """Ground-truth rule: strict mode in every script with a shebang, product hidden folders included (philips'
    `.clusterfuzzlite/build.sh`)."""

    def _shell(self, files: dict[str, str]) -> Status:
        with temp_project({"main.c": "int main(void) { return 0; }\n", **files}) as root:
            result = compiler_warnings.run(make_context(root))
        return next(place.result.status for place in result.places if place.ecosystem == "Shell")

    def test_a_script_in_a_product_hidden_folder_is_asked(self) -> None:
        self.assertEqual(self._shell({".clusterfuzzlite/build.sh": "#!/bin/bash -u\nmake\n"}), Status.FAIL)
        strict = {".clusterfuzzlite/build.sh": "#!/bin/bash\nset -euo pipefail\nmake\n"}
        self.assertEqual(self._shell(strict), Status.PASS)

    def test_a_later_plus_option_undoes_strict_mode(self) -> None:
        scripts = {
            "a.sh": "#!/bin/bash\nset -euo pipefail\nset +e\nmake\n",
            "b.sh": "#!/bin/bash\nset -euo pipefail\nset +o pipefail\nmake\n",
        }
        with temp_project(scripts) as root:
            lacks = {found.origin.path: found.lacks for found in make_context(root).facts.of(StrictMode)}
        self.assertEqual(lacks, {"a.sh": "-e", "b.sh": "-o pipefail"})

    def test_each_shell_script_suffix_is_read_and_a_skipped_file_does_not_stop_the_reading(self) -> None:
        lax = "#!/bin/bash\nmake\n"
        files = {
            "README.md": "# x\n",
            "a.bash": lax,
            "b.zsh": "#!/bin/zsh\nmake\n",
            "c.ksh": "#!/bin/ksh\nmake\n",
            "d.SH": lax,
            "run": lax,
            "third_party/x.sh": lax,
            "tool": "#!/usr/bin/env python3\n",
            "x.ps1": "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n",
            "y.sh": "#!/bin/sh -eu\nmake\n",
            "zz.sh": lax,
        }
        with temp_project(files) as root:
            found = {fact.origin.path: fact.lacks for fact in make_context(root).facts.of(StrictMode)}
        lax_ones = dict.fromkeys(("a.bash", "b.zsh", "c.ksh", "d.SH", "run", "zz.sh"), "-e -u -o pipefail")
        self.assertEqual(found, {**lax_ones, "x.ps1": "", "y.sh": ""})

    def test_a_script_s_strict_mode_is_its_source_s_language(self) -> None:
        """#881: a `.zsh` file and a suffixless script run by zsh are Zsh; a `.sh` file is Shell whatever runs it."""
        lax = "make\n"
        files = {
            "a.zsh": f"#!/bin/zsh\n{lax}",
            "b": f"#!/usr/bin/env zsh\n{lax}",
            "c.sh": f"#!/bin/zsh\n{lax}",
            "d": f"#!/bin/bash\n{lax}",
            "e.bash": f"#!/bin/bash\n{lax}",
        }
        with temp_project(files) as root:
            found = {fact.origin.path: fact.language for fact in make_context(root).facts.of(StrictMode)}
        self.assertEqual(found, {"a.zsh": "Zsh", "b": "Zsh", "c.sh": "Shell", "d": "Shell", "e.bash": "Shell"})

    def test_the_shell_s_flags_are_read_past_env_s_options(self) -> None:
        """`env -S` splits the rest into words: its own options are not the shell's (#909)."""
        cases = {
            "#!/usr/bin/env -S bash -eu\n": "-o pipefail",
            "#!/usr/bin/env -S bash -euo pipefail\n": "",
            "#!/usr/bin/env -S bash -e -u\n": "-o pipefail",
            "#!/usr/bin/env -S -i bash -e\n": "-u -o pipefail",
            "#!/usr/bin/env -S bash\n": "-e -u -o pipefail",
            "#!/usr/bin/env -u HOME -S bash -eu\n": "-o pipefail",
            "#!/usr/bin/env -C /srv --unset=HOME -S bash -eu\n": "-o pipefail",
            "#!/usr/bin/env --chdir /srv --unset HOME -S bash -eu\n": "-o pipefail",
            "#!/usr/bin/env --split-string=bash -euo pipefail\n": "",
            "#!/bin/bash -eu\n": "-o pipefail",
            "#!/bin/sh -eu\n": "",
        }
        for shebang, lacks in cases.items():
            with self.subTest(shebang=shebang), temp_project({"a.sh": f"{shebang}make\n"}) as root:
                [found] = make_context(root).facts.of(StrictMode)
                self.assertEqual(found.lacks, lacks)

    def test_only_a_script_that_stops_on_the_first_failure_has_the_core(self) -> None:
        """The core rule (docs/rules.md section 2): `-e` is the core; `-u` and pipefail, the rest."""
        files = {
            "a.sh": "#!/bin/bash\nset -eu\n",
            "b.sh": "#!/bin/sh\nset -e\n",
            "c.sh": "#!/bin/bash\nset -u -o pipefail\n",
            "d.sh": "#!/bin/sh\nset -eu\n",
            "e.ps1": "$ErrorActionPreference = 'Stop'\n",
            "f.ps1": "Set-StrictMode -Version Latest\n",
        }
        with temp_project(files) as root:
            found = {fact.origin.path: (fact.lacks, fact.rest_only) for fact in make_context(root).facts.of(StrictMode)}
        self.assertEqual(
            found,
            {
                "a.sh": ("-o pipefail", True),
                "b.sh": ("-u", True),
                "c.sh": ("-e", False),
                "d.sh": ("", False),
                "e.ps1": ("Set-StrictMode -Version Latest", True),
                "f.ps1": ("$ErrorActionPreference = 'Stop'", False),
            },
        )
        self.assertEqual(self._shell({"a.sh": files["a.sh"]}), Status.WARN)
        self.assertEqual(self._shell({"a.sh": files["a.sh"], "c.sh": files["c.sh"]}), Status.FAIL)


class PiHoleTests(unittest.TestCase):
    def _facts(self, *lines: str) -> Facts:
        with temp_project({**PI_HOLE, **github_job("ubuntu-latest", *lines)}) as root:
            return make_context(root).facts

    def test_a_variable_set_on_every_path_takes_each_value(self) -> None:
        """`RUNTIME` is docker or podman wherever it is used, inside the function too; the `else` exits."""
        programs = {resolved(command)[:2] for command in self._facts("DISTRO=debian_12 bash test/run.sh").of(Command)}
        for runtime in ("docker", "podman"):
            with self.subTest(runtime=runtime):
                self.assertIn((runtime, "buildx"), programs)
                self.assertIn((runtime, "run"), programs)

    def test_a_variable_one_path_does_not_set_is_not_known(self) -> None:
        for script in (
            "if true; then T=ruff; fi; $T check .",
            "T=ruff; read -r T; $T check .",
        ):
            with self.subTest(script=script):
                found = [resolved(command) for command in self._facts(script).of(Command)]
                self.assertFalse([argv for argv in found if argv[:1] == ("ruff",)], found)

    def test_bats_runs_in_the_container_the_script_starts(self) -> None:
        with temp_project({**PI_HOLE, **github_job("ubuntu-latest", "DISTRO=debian_12 bash test/run.sh")}) as root:
            result = run_check(tests_run, make_context(root))
        self.assertEqual(result.status, Status.PASS, result.message)
        self.assertIn("run by bats", result.message)
