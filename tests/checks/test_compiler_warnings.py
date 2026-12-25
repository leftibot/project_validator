from __future__ import annotations

import json
import unittest

from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Facts, Origin
from project_validator.facts.build import Applies, CompilerOption
from project_validator.facts.flags import build_options
from project_validator.tools.toolchains import Flag
from tests.support import (
    BARE_PROJECT,
    CI_FILES,
    OUTSIDE_TRIGGER,
    WELL_CONFIGURED,
    WELL_CONFIGURED_RUST,
    c_family_layouts_built_with,
    ci_running,
    github_job,
    make_context,
    run_as,
    run_in_every_layout,
    run_in_layout,
    temp_project,
)
from tests.test_uncompiled import _demo

# cmake_template's layout: warnings on an INTERFACE target, set by a function, linked through an alias.
CMAKE_TEMPLATE = {
    "CMakeLists.txt": "include(cmake/CompilerWarnings.cmake)\n"
    "add_library(myproject_warnings INTERFACE)\n"
    "myproject_set_project_warnings(myproject_warnings)\n"
    "add_library(myproject::myproject_warnings ALIAS myproject_warnings)\n"
    "add_subdirectory(src)\n",
    "cmake/CompilerWarnings.cmake": "function(myproject_set_project_warnings target)\n"
    "  target_compile_options(${target} INTERFACE -Wall -Wextra -Wpedantic -Wshadow -Wconversion\n"
    "    $<$<CXX_COMPILER_ID:MSVC>:/W4;/permissive->)\n"
    "endfunction()\n",
    "src/CMakeLists.txt": "add_library(sample_library sample_library.cpp)\n"
    "target_link_libraries(sample_library PRIVATE myproject::myproject_warnings)\n"
    "add_executable(intro main.cpp)\n"
    "target_link_libraries(intro PRIVATE myproject::myproject_warnings sample_library)\n",
    "src/sample_library.cpp": "int f() { return 0; }\n",
    "src/main.cpp": "int main() { return 0; }\n",
}


def _set(flag: Flag, *options: str) -> bool:
    """Whether a build file listing `options` sets `flag` (an option may take it back)."""
    facts = Facts(
        CompilerOption(origin=Origin(path="CMakeLists.txt"), build_system="CMake", option=option, applies=Applies())
        for option in options
    )
    return bool(list(build_options(flag, frozenset({"C++"}))(facts, None)))


class CompilerWarningsTests(unittest.TestCase):
    def test_declares_the_languages_it_judges(self) -> None:
        # Profiles and plugins add languages, so only the stable ones are pinned.
        self.assertLessEqual(C_FAMILY | {"Python", "Rust"}, compiler_warnings.languages)

    GCC_FLAGS = "-Wall -Wextra -Wpedantic -Wshadow -Wconversion"
    # Linux (GCC by default) and Windows (MSVC by default).
    MSVC_CI = json.dumps(
        {
            "jobs": {
                "linux": {"runs-on": "ubuntu-latest", "steps": [{"run": "cmake -S . -B build"}]},
                "windows": {"runs-on": "windows-latest", "steps": [{"run": "cmake -S . -B build"}]},
            }
        }
    )

    # Meson passes -Wall by default (warning_level 1), so Meson projects are judged separately.
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(
            self, compiler_warnings, files, c_family_layouts_built_with(compiler_warnings, "CMake")
        )

    def test_fails_when_no_warning_flags_are_found(self) -> None:
        result = self._run(BARE_PROJECT)
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("-Wall", result.message)

    def test_passes_with_the_well_configured_fixture(self) -> None:
        result = self._run(WELL_CONFIGURED)
        self.assertEqual(result.status, Status.PASS, result)

    def test_a_project_wide_negation_takes_a_flag_back_and_one_targets_does_not(self) -> None:
        options = f"add_compile_options({self.GCC_FLAGS})\n"
        negated = self._run({"CMakeLists.txt": options + "add_compile_options(-Wno-shadow)\n"})
        self.assertEqual(negated.message, "missing compiler warning flags: -Wshadow")
        target = "add_library(x a.cpp)\ntarget_compile_options(x PRIVATE -Wno-shadow)\n"
        self.assertEqual(self._run({"CMakeLists.txt": options + target}).status, Status.PASS)

    def test_flags_count_for_the_targets_the_build_applies_them_to(self) -> None:
        """cpp-best-practices/cmake_template: every target links the warnings target (docs/rules.md section 4)."""
        self.assertEqual(run_in_layout(self, "CMake C++", compiler_warnings, CMAKE_TEMPLATE).status, Status.PASS)
        unlinked = {
            **CMAKE_TEMPLATE,
            "src/CMakeLists.txt": CMAKE_TEMPLATE["src/CMakeLists.txt"].replace(
                " myproject::myproject_warnings sample_library", " sample_library"
            ),
        }
        result = run_in_layout(self, "CMake C++", compiler_warnings, unlinked)
        # The lines of the target built without them are absent; the rest keep theirs (#938).
        self.assertEqual(result.status, Status.FAIL)
        self.assertTrue(result.message.endswith(", but a target compiles 1 file without the setting"), result)
        self.assertEqual(
            result.details, ("src/main.cpp", "apply the setting to every target compiling them (docs/reading.md)")
        )
        self.assertEqual(result.places[0].result.histogram, (((), 0.5), (("absent",), 0.5)))

    def test_w_silences_every_warning_project_wide(self) -> None:
        options = f"add_compile_options({self.GCC_FLAGS})\n"
        silenced = self._run({"CMakeLists.txt": options + "add_compile_options(-w)\n"})
        self.assertEqual(silenced.status, Status.FAIL)
        target = "add_library(x a.cpp)\ntarget_compile_options(x PRIVATE -w)\n"
        self.assertEqual(self._run({"CMakeLists.txt": options + target}).status, Status.PASS)

    def test_passes_with_the_minimum_gcc_and_clang_flags(self) -> None:
        result = self._run({"CMakeLists.txt": f"add_compile_options({self.GCC_FLAGS})\n"})
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("-Wconversion", result.message)

    def test_cmake_template_style_lists_count(self) -> None:
        result = self._run(
            {
                "cmake/CompilerWarnings.cmake": """\
                    set(CLANG_WARNINGS
                        -Wall
                        -Wextra # reasonable and standard
                        -Wshadow
                        -Wconversion
                        -pedantic)
                    target_compile_options(${project_name} INTERFACE ${CLANG_WARNINGS})
                """,
            }
        )
        self.assertEqual(result.status, Status.PASS)

    def test_warns_and_lists_missing_flags(self) -> None:
        result = self._run({"CMakeLists.txt": "add_compile_options(-Wall -Wextra)\n"})
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("-Wpedantic", result.message)
        self.assertIn("-Wshadow", result.message)
        self.assertIn("-Wconversion", result.message)
        self.assertNotIn("-Wall,", result.message)

    def test_similar_flags_do_not_count(self) -> None:
        result = self._run({"CMakeLists.txt": "add_compile_options(-Wshadow=local -Wno-conversion -Wall-extra)\n"})
        self.assertEqual(result.status, Status.FAIL)

    def test_commented_out_flags_do_not_count(self) -> None:
        result = self._run({"CMakeLists.txt": f"# add_compile_options({self.GCC_FLAGS})\n"})
        self.assertEqual(result.status, Status.FAIL)

    def test_msvc_in_ci_requires_msvc_flags(self) -> None:
        result = self._run(
            {"CMakeLists.txt": f"add_compile_options({self.GCC_FLAGS})\n", ".github/workflows/ci.yml": self.MSVC_CI}
        )
        self.assertEqual(
            result,
            Result.warned(
                "missing compiler warning flags: /W4, /permissive- for msvc",
                f"found {self.GCC_FLAGS} for gcc",
                "enable /W4, /permissive- for msvc",
                cause="core-only",
            ),
        )

    def test_msvc_in_ci_passes_with_msvc_flags(self) -> None:
        result = self._run(
            {
                "CMakeLists.txt": f"""\
                    if(MSVC)
                      add_compile_options(/Wall /permissive-)
                    else()
                      add_compile_options({self.GCC_FLAGS})
                    endif()
                """,
                ".github/workflows/ci.yml": self.MSVC_CI,
            }
        )
        self.assertEqual(result.status, Status.PASS)

    def test_lowercase_msvc_flags_do_not_count(self) -> None:
        result = self._run(
            {
                "CMakeLists.txt": f"add_compile_options({self.GCC_FLAGS} /w4 /permissive-)\n",
                ".github/workflows/ci.yml": self.MSVC_CI,
            }
        )
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("/W4", result.message)

    def test_msvc_flags_are_not_required_without_msvc_in_ci(self) -> None:
        result = self._run(
            {
                "CMakeLists.txt": f"add_compile_options({self.GCC_FLAGS})\n",
                **github_job("ubuntu-latest", "make"),
            }
        )
        self.assertEqual(result.status, Status.PASS)

    def test_flags_of_a_compiler_ci_does_not_use_do_not_count(self) -> None:
        result = self._run({"CMakeLists.txt": "add_compile_options(/W4 /permissive-)\n"})
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("-Wall", result.message)

    def test_each_compiler_ci_uses_is_judged_by_the_flags_set_for_it(self) -> None:
        result = self._run(
            {
                "CMakeLists.txt": (
                    f"if(CMAKE_CXX_COMPILER_ID STREQUAL GNU)\n  add_compile_options({self.GCC_FLAGS})\nendif()\n"
                ),
                **github_job("ubuntu-latest", "CXX=clang++ cmake -S . -B build", matrix={"compiler": ["gcc", "clang"]}),
            }
        )
        self.assertEqual(
            result,
            Result.warned(
                "missing compiler warning flags: -Wall, -Wextra, -Wpedantic, -Wshadow, -Wconversion for clang",
                f"found {self.GCC_FLAGS} for gcc",
                "enable -Wall, -Wextra, -Wpedantic, -Wshadow, -Wconversion for clang",
                cause="core-only",
            ),
        )

    def test_meson_passes_wall_unless_told_otherwise(self) -> None:
        layouts = c_family_layouts_built_with(compiler_warnings, "Meson")
        result = run_in_every_layout(self, compiler_warnings, {}, layouts)
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(result.details, ("found -Wall", "enable -Wextra, -Wpedantic, -Wshadow, -Wconversion"))

    def test_meson_warning_levels_pass_their_flags(self) -> None:
        build = (
            "project('app', 'cpp', default_options: ['warning_level=3'])\n"
            "add_project_arguments('-Wshadow', '-Wconversion', language: ['c', 'cpp'])\n"
        )
        layouts = c_family_layouts_built_with(compiler_warnings, "Meson")
        result = run_in_every_layout(self, compiler_warnings, {"meson.build": build}, layouts)
        self.assertEqual(result, Result.passed(f"strict compiler warning flags are enabled: {self.GCC_FLAGS}"))


class JavaScriptLinterReachTests(unittest.TestCase):
    def test_a_linter_counts_in_the_units_its_run_reaches(self) -> None:
        """Its command and its run reach web/ only, so api/ has no linter (ground-truth rule, 2026-12-07)."""
        package = json.dumps({"name": "p", "devDependencies": {"eslint": "9"}})
        units = {"web/package.json": package, "web/a.js": "let a = 1;\n", "api/package.json": package, "api/b.js": ""}
        files = {
            **units,
            "eslint.config.js": "export default [];\n",
            **github_job("ubuntu-latest", "cd web && npx eslint ."),
        }
        with temp_project(files) as root:
            result = compiler_warnings.run(make_context(root))
        statuses = {place.unit: place.result.status for place in result.places}
        self.assertEqual((statuses["web"], statuses["api"]), (Status.PASS, Status.FAIL))


class PythonCompilerWarningsTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, compiler_warnings, files, PYTHON)

    def test_warnings_as_errors_in_any_spelling_passes(self) -> None:
        spellings = {
            "python -W error": github_job("ubuntu-latest", "python3.14 -X dev -W error -m unittest"),
            "pytest -W error": github_job("ubuntu-latest", "pytest -q -W error"),
            "PYTHONWARNINGS": github_job("ubuntu-latest", "PYTHONWARNINGS=error python -m pytest"),
            "pyproject filterwarnings": {"pyproject.toml": "[tool.pytest.ini_options]\nfilterwarnings = ['error']\n"},
            "pytest.ini filterwarnings": {"pytest.ini": "[pytest]\nfilterwarnings =\n    error\n"},
        }
        for spelling, files in spellings.items():
            with self.subTest(spelling):
                # Named for what it does, not by one spelling: filterwarnings is no -W error (#248).
                expected = Result.passed("strict Python warning settings are enabled: warnings as errors")
                self.assertEqual(self._run(files), expected)

    def test_warnings_as_errors_in_any_ci_passes(self) -> None:
        """Unknown where a trigger set outside the repository runs it."""
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                expected = Status.UNKNOWN if provider in OUTSIDE_TRIGGER else Status.PASS
                self.assertEqual(self._run(ci_running(provider, "python -W error -m pytest")).status, expected)

    def test_fails_when_warnings_are_not_errors(self) -> None:
        result = self._run(github_job("ubuntu-latest", "python -W ignore -m pytest && cmake -DCMAKE_CXX_FLAGS=-Werror"))
        hint = 'run the tests with -W error (or filterwarnings = ["error"] in the pytest settings)'
        self.assertEqual(
            result, Result.failed("no Python warning settings found; enable at least warnings as errors", hint)
        )

    def test_c_and_cxx_flags_do_not_count(self) -> None:  # duplicate: ok
        self.assertEqual(self._run(WELL_CONFIGURED).status, Status.FAIL)


class RustCompilerWarningsTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, compiler_warnings, files, RUST)

    def test_passes_with_clippy_denied_warnings_and_pedantic_lints(self) -> None:
        self.assertEqual(
            self._run(dict(WELL_CONFIGURED_RUST)),
            Result.passed("strict Rust lint settings are enabled: cargo clippy -D warnings clippy::pedantic"),
        )

    def test_settings_in_cargo_and_source_files_count(self) -> None:
        files = {
            ".cargo/config.toml": '[build]\nrustflags = ["-D", "warnings"]\n',
            "src/lib.rs": "#![warn(clippy::pedantic)]\n",
            **github_job("ubuntu-latest", "cargo clippy"),
        }
        self.assertEqual(self._run(files).status, Status.PASS)

    def test_denying_warnings_in_cargo_lints_or_crate_attributes_counts(self) -> None:
        settings = {"Cargo.toml": '[lints.rust]\nwarnings = "deny"\n', "src/main.rs": "#![deny(warnings)]\n"}
        for name, text in settings.items():
            with self.subTest(name):
                result = self._run({name: text, **github_job("ubuntu-latest", "cargo clippy -- -W clippy::pedantic")})
                self.assertEqual(result.status, Status.PASS)

    def test_workspace_lints_count_only_where_a_crate_opts_in(self) -> None:
        """`[workspace.lints]` applies only to crates that set `lints.workspace = true` (#589)."""
        workspace = {
            "Cargo.toml": '[workspace]\nmembers = ["a"]\n\n[workspace.lints.rust]\nwarnings = "deny"\n\n'
            '[workspace.lints.clippy]\npedantic = { level = "warn", priority = -1 }\n',
            "a/src/lib.rs": "",
            **github_job("ubuntu-latest", "cargo clippy --workspace"),
        }
        crate = '[package]\nname = "a"\n'
        for manifest, status in ((crate, Status.WARN), (f"{crate}[lints]\nworkspace = true\n", Status.PASS)):
            with self.subTest(manifest=manifest):
                self.assertEqual(self._run({**workspace, "a/Cargo.toml": manifest}).status, status)
        # A crate that opts in with no workspace above it inherits nothing.
        alone = {
            "Cargo.toml": f"{crate}[lints]\nworkspace = true\n",
            "src/lib.rs": "",
            **github_job("ubuntu-latest", "cargo clippy"),
        }
        self.assertEqual(self._run(alone).status, Status.WARN)

    def test_lints_reach_their_own_package_and_cargo_configuration_every_package_below(self) -> None:
        """A package's `[lints]` miss a nested package; `.cargo/config.toml` above both reaches it."""
        files = {
            "Cargo.toml": '[package]\nname = "app"\n\n[lints.rust]\nwarnings = "deny"\n\n'
            '[lints.clippy]\npedantic = "warn"\n',
            "src/lib.rs": "",
            "tool/Cargo.toml": '[package]\nname = "tool"\n',
            "tool/src/main.rs": "",
            **github_job("ubuntu-latest", "cargo clippy"),
        }
        result = self._run(files)
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("tool: -D warnings is found but reaches none of the Rust files in tool", result.details)
        config = {".cargo/config.toml": '[build]\nrustflags = ["-D", "warnings", "-W", "clippy::pedantic"]\n'}
        self.assertEqual(self._run({**files, **config}).status, Status.PASS)

    def test_warns_and_lists_missing_lints(self) -> None:
        result = self._run(github_job("ubuntu-latest", "cargo clippy -- -Dwarnings"))
        self.assertEqual(
            result,
            Result.warned(
                "missing Rust lint settings: clippy::pedantic",
                "found cargo clippy -D warnings",
                "enable clippy::pedantic",
                cause="core-only",
            ),
        )

    def test_fails_without_lint_settings(self) -> None:
        result = self._run(github_job("ubuntu-latest", "cargo build -Dwarnings_as_errors"))
        self.assertEqual(
            result,
            Result.failed(
                "no Rust lint settings found; enable at least cargo clippy -D warnings clippy::pedantic",
                'run cargo clippy, deny warnings (-D warnings or [lints.rust] warnings = "deny") and enable '
                "clippy::pedantic",
            ),
        )


class MixedLanguageCompilerWarningsTests(unittest.TestCase):
    def test_every_language_needs_strict_warnings_and_findings_are_labelled(self) -> None:
        result = run_as(self, compiler_warnings, dict(WELL_CONFIGURED), CXX, PYTHON)
        self.assertEqual(result.status, Status.FAIL)
        self.assertTrue(result.message.startswith("C++: strict compiler warning flags are enabled: -Wall"))
        missing = "; Python: no Python warning settings found; enable at least warnings as errors"
        self.assertTrue(result.message.endswith(missing))


class UnreadSettingsTests(unittest.TestCase):
    """Flags found, beside a CMake file not read that may undo them: unknown (docs/rules.md section 1, rule 3)."""

    FLAGS = "strict compiler warning flags are enabled: -Wall -Wextra -Wpedantic -Wshadow -Wconversion"

    def _files(self) -> dict[str, str]:
        files = {path: text for path, text in _demo("ON").items() if path != "examples/orphan.cpp"}
        return {
            **files,
            "CMakeLists.txt": files["CMakeLists.txt"] + "include(src/extra.cmake)\n",
            "src/extra.cmake": "set(X (\n",
        }

    def test_a_pass_resting_on_a_setting_not_read_is_unknown_keeping_its_floor(self) -> None:
        with temp_project(self._files()) as root:
            result = compiler_warnings.run(make_context(root))
        self.assertEqual(
            (result.status, result.message, result.floor),
            (
                Status.UNKNOWN,
                f"{self.FLAGS}, but whether its settings leave it in effect is unknown: a setting is not read",
                1.0,
            ),
        )
        self.assertIn("src/extra.cmake", str(result.details[0]))

    def test_allowing_unknowns_judges_what_was_read(self) -> None:
        with temp_project(self._files()) as root:
            result = compiler_warnings.run(make_context(root, Options(allow_unknown=True)))
        self.assertEqual((result.status, result.message), (Status.PASS, self.FLAGS))


class TakenBackTests(unittest.TestCase):
    def test_a_warning_flag_is_taken_back_by_warnings_off_and_a_w_flag_by_its_no_form(self) -> None:
        pedantic, w4, shadow = Flag("-pedantic", "-pedantic"), Flag("/W4", "/W4"), Flag("-Wshadow", "-Wshadow")
        for flag, options, expected in (
            (pedantic, ("-pedantic",), True),
            (pedantic, ("-pedantic", "-w"), False),
            (w4, ("/W4", "/W0"), False),
            (w4, ("/W4", "-W0"), False),
            (w4, ("/W4", "-w"), False),
            # MSVC's switches leave GCC and Clang's flags: only `-w` turns those off.
            (pedantic, ("-pedantic", "/w"), True),
            (Flag("-Wall", "-Wall"), ("-Wall", "/W0"), True),
            (shadow, ("-Wshadow", "-W0"), True),
            (w4, ("/W4", "-Wno-4"), True),
            (shadow, ("-Wshadow", "-Wno-shadow"), False),
            (Flag("-fcf-protection", "-fcf-protection"), ("-fcf-protection", "-w"), True),
        ):
            with self.subTest(options=options):
                self.assertEqual(_set(flag, *options), expected)
