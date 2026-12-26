from __future__ import annotations

import json
import unittest
from typing import ClassVar

from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Facts, Origin
from project_validator.facts.build import Applies, CompilerOption
from project_validator.facts.flags import build_options
from project_validator.questions.practices import warning_answers
from project_validator.tools.toolchains import Flag
from tests.support import (
    BARE_PROJECT,
    GITHUB_WORKFLOW,
    WELL_CONFIGURED,
    WELL_CONFIGURED_RUST,
    c_family_layouts_built_with,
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
            Result.failed(
                "the core of the compiler warning flags is missing: /W4 for msvc",
                f"found {self.GCC_FLAGS} for gcc",
                "enable /W4, /permissive- for msvc",
                cause="no-core",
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
        self.assertEqual(result.status, Status.FAIL)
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
            Result.failed(
                "the core of the compiler warning flags is missing: -Wall for clang",
                f"found {self.GCC_FLAGS} for gcc",
                "enable -Wall, -Wextra, -Wpedantic, -Wshadow, -Wconversion for clang",
                cause="no-core",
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
    """Python's core is the test run's default warnings not lowered, its rest -X dev; warnings made errors are
    warnings-as-errors (docs/rules.md section 2, #872)."""

    CORE = "the test run's default warnings"
    HINT = "run the tests in CI keeping Python's default warnings (no -W ignore or -p no:warnings), with -X dev"
    NO_CORE = f"no Python warning settings found; enable at least {CORE}, -X dev"

    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, compiler_warnings, files, PYTHON)

    def _job(self, *steps: str, **files: str) -> Result:
        return self._run({**github_job("ubuntu-latest", *steps), **files})

    def test_a_test_run_with_dev_mode_passes(self) -> None:
        lines = (
            "python -X dev -m pytest",
            "python3.14 -Xdev -m unittest",
            "PYTHONDEVMODE=1 pytest -q",
            "python -X dev -m coverage run -m pytest",
        )
        passed = Result.passed(f"strict Python warning settings are enabled: {self.CORE}, -X dev")
        self.assertEqual([self._job(line) for line in lines], [passed] * len(lines))

    def test_a_test_run_alone_is_the_core(self) -> None:
        warned = Result.warned(
            "missing Python warning settings: -X dev", f"found {self.CORE}", "enable -X dev", cause="core-only"
        )
        lines = ("pytest", "python -m unittest discover", "python -W error -m pytest", "py.test -q")
        self.assertEqual([self._job(line) for line in lines], [warned] * len(lines))

    def test_without_a_test_run_there_is_no_core(self) -> None:
        failed = Result.failed(self.NO_CORE, self.HINT)
        lines = ("python -m build", "ruff check .", "python -m pip install -e .")
        self.assertEqual([self._job(line) for line in lines], [failed] * len(lines))

    def test_lowered_on_the_command_line_no_core(self) -> None:
        lines = (
            "python -W ignore -m pytest",
            "pytest -p no:warnings",
            "pytest --disable-warnings",
            "PYTHONWARNINGS=ignore python -m pytest",
            "python -W error -W ignore -m unittest",
        )
        found = [self._job(line).message for line in lines]
        self.assertEqual(found, [self.NO_CORE] * len(lines))

    def test_dev_mode_without_the_core_is_no_core(self) -> None:
        result = self._job("python -X dev -W ignore -m pytest")
        self.assertEqual(
            (result.status, result.message, result.details),
            (
                Status.FAIL,
                f"the core of the Python warning settings is missing: {self.CORE}",
                ("found -X dev", f"enable {self.CORE}"),
            ),
        )

    def test_one_category_ignored_or_ignoring_overridden_keeps_the_core(self) -> None:
        lines = ("python -W ignore::DeprecationWarning -m pytest", "python -W ignore -W default -m pytest")
        self.assertEqual([self._job(line).status for line in lines], [Status.WARN] * 2)

    def test_pytest_settings_lowering_them_fail_naming_where(self) -> None:
        lowering = {
            "pytest.ini": "[pytest]\nfilterwarnings =\n    error\n    ignore\n",
            "pyproject.toml": '[tool.pytest.ini_options]\nfilterwarnings = ["ignore"]\n',
            "setup.cfg": "[tool:pytest]\naddopts = -p no:warnings\n",
            "tox.ini": "[pytest]\naddopts = -q -W ignore\n",
        }
        found = [self._job("python -X dev -m pytest", **{path: text}).details[-1] for path, text in lowering.items()]
        self.assertEqual(found, [f"{self.CORE}: missing in {path}" for path in lowering])

    def test_pytest_settings_lower_pytest_s_runs_only(self) -> None:
        settings = {"pytest.ini": "[pytest]\nfilterwarnings = ignore\n"}
        found = [self._job(line, **settings).status for line in ("pytest", "python -m unittest")]
        self.assertEqual(found, [Status.FAIL, Status.WARN])

    def test_pytest_settings_lower_the_runs_below_them_only(self) -> None:
        manifest = "[project]\nname = 'p'\n"
        files = {
            "web/pyproject.toml": manifest,
            "web/a.py": "",
            "api/pyproject.toml": manifest,
            "api/b.py": "",
            "api/pytest.ini": "[pytest]\nfilterwarnings = ignore\n",
            **github_job("ubuntu-latest", "cd web && python -X dev -m pytest", "cd api && python -X dev -m pytest"),
        }
        with temp_project(files) as root:
            result = compiler_warnings.run(make_context(root))
        statuses = {place.unit: place.result.status for place in result.places}
        self.assertEqual((statuses["web"], statuses["api"]), (Status.PASS, Status.FAIL))

    def test_a_later_filter_overrides_ignoring(self) -> None:
        kept = (
            {"pytest.ini": "[pytest]\nfilterwarnings =\n    ignore\n    error\n"},
            {"pyproject.toml": '[tool.pytest.ini_options]\nfilterwarnings = ["ignore", "default"]\n'},
            {"pyproject.toml": '[tool.pytest.ini_options]\nfilterwarnings = ["ignore::UserWarning"]\n'},
        )
        self.assertEqual([self._job("pytest", **files).status for files in kept], [Status.WARN] * 3)

    def test_a_test_run_counts_in_the_units_it_reaches(self) -> None:
        manifest = "[project]\nname = 'p'\n"
        files = {
            "web/pyproject.toml": manifest,
            "web/a.py": "",
            "api/pyproject.toml": manifest,
            "api/b.py": "",
            **github_job("ubuntu-latest", "cd web && python -X dev -m pytest"),
        }
        with temp_project(files) as root:
            result = compiler_warnings.run(make_context(root))
        statuses = {place.unit: place.result.status for place in result.places}
        self.assertEqual((statuses["web"], statuses["api"]), (Status.PASS, Status.FAIL))

    def test_c_and_cxx_flags_do_not_count(self) -> None:  # duplicate: ok
        self.assertEqual(self._run(WELL_CONFIGURED).status, Status.FAIL)


class RustCompilerWarningsTests(unittest.TestCase):
    """rustc's defaults not lowered are the core; an allow-by-default lint group is the rest (docs/rules.md section 2,
    #869). clippy is `static-analysis`, warnings denied `warnings-as-errors`."""

    CRATE: ClassVar[dict[str, str]] = {"Cargo.toml": '[package]\nname = "a"\n', "src/lib.rs": ""}
    HINT = (
        "compile with cargo in CI, keeping rustc's default warnings (no #![allow(warnings)], -A warnings or "
        '--cap-lints allow), and turn on an allow-by-default group ([lints.rust] rust_2018_idioms = "warn")'
    )

    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, compiler_warnings, files, RUST)

    def _tested(self, **files: str) -> Result:
        return self._run({**self.CRATE, **files, **github_job("ubuntu-latest", "cargo test")})

    def test_passes_with_the_defaults_and_an_allow_by_default_group(self) -> None:
        self.assertEqual(
            self._run(dict(WELL_CONFIGURED_RUST)),
            Result.passed(
                "strict Rust warning settings are enabled: rustc's default warnings, an allow-by-default lint group"
            ),
        )

    def test_the_defaults_alone_warn(self) -> None:
        self.assertEqual(
            self._tested(),
            Result.warned(
                "missing Rust warning settings: an allow-by-default lint group",
                "found rustc's default warnings",
                "enable an allow-by-default lint group",
                cause="core-only",
            ),
        )

    def test_clippy_and_denied_warnings_are_not_the_rest(self) -> None:
        files = {**self.CRATE, **github_job("ubuntu-latest", "cargo clippy -- -D warnings -W clippy::pedantic")}
        self.assertEqual(self._run(files).status, Status.WARN)

    def test_a_group_turned_on_anywhere_the_build_reads_it_counts(self) -> None:
        manifest = self.CRATE["Cargo.toml"]
        each = (
            {"Cargo.toml": manifest + '[lints.rust]\nrust_2018_idioms = "warn"\n'},
            {"Cargo.toml": manifest + "[lints.rust]\nlet_underscore = { level = 'deny', priority = -1 }\n"},
            {"src/lib.rs": "#![warn(missing_docs, rust_2018_idioms)]\n"},
            {".cargo/config.toml": '[build]\nrustflags = ["-W", "rust-2021-compatibility"]\n'},
        )
        # Whole lists, not subtests: CI's mutation run counts no subtest failure.
        self.assertEqual([self._tested(**files).status for files in each], [Status.PASS] * len(each))
        # Allowed, with a reason: no suppression breach, and no rest.
        allowed = {"src/lib.rs": "// The 2015 idioms stay until the edition moves.\n#![allow(rust_2018_idioms)]\n"}
        self.assertEqual(self._tested(**allowed).status, Status.WARN)

    def test_lowered_defaults_lack_the_core_naming_where(self) -> None:
        manifest = self.CRATE["Cargo.toml"]
        each = (
            ("src/lib.rs", "#![allow(warnings)]\n"),
            ("Cargo.toml", manifest + '[lints.rust]\nwarnings = "allow"\n'),
            (".cargo/config.toml", '[build]\nrustflags = ["--cap-lints", "allow"]\n'),
        )
        failed = (
            "no Rust warning settings found; enable at least rustc's default warnings, an allow-by-default lint group"
        )
        self.assertEqual(
            [self._tested(**{path: text}) for path, text in each],
            [Result.failed(failed, self.HINT, f"rustc's default warnings: missing in {path}") for path, _ in each],
        )

    def test_capped_at_warn_or_lowered_for_rustdoc_alone_the_defaults_stay(self) -> None:
        """`--cap-lints warn` caps denied lints at warnings, keeping them; rustdoc's flags lower only rustdoc's."""
        configs = ('[build]\nrustflags = ["--cap-lints", "warn"]\n', '[build]\nrustdocflags = ["-A", "warnings"]\n')
        lines = ("cargo rustc -- --cap-lints warn", 'RUSTDOCFLAGS="-A warnings" cargo test')
        found = [self._tested(**{".cargo/config.toml": config}).status for config in configs]
        found += [self._run({**self.CRATE, **github_job("ubuntu-latest", line)}).status for line in lines]
        self.assertEqual(found, [Status.WARN] * 4)

    def test_defaults_lowered_on_the_command_line_are_no_core(self) -> None:
        lines = ('RUSTFLAGS="-A warnings" cargo build', "cargo rustc -- --cap-lints allow")
        found = [self._run({**self.CRATE, **github_job("ubuntu-latest", line)}).status for line in lines]
        self.assertEqual(found, [Status.FAIL] * 2)

    def test_a_reusable_step_running_cargo_compiles_with_the_defaults(self) -> None:
        step = {"uses": "reactivecircus/android-emulator-runner@v2", "with": {"script": "cargo test"}}
        workflow = {"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": [step]}}}
        result = self._run({**self.CRATE, GITHUB_WORKFLOW: json.dumps(workflow)})
        self.assertEqual(result.details[0], "found rustc's default warnings")

    def test_without_cargo_in_ci_there_is_no_core(self) -> None:
        self.assertEqual(self._run(dict(self.CRATE)).status, Status.FAIL)

    def test_workspace_lints_count_only_where_a_crate_opts_in(self) -> None:
        """`[workspace.lints]` applies only to crates that set `lints.workspace = true` (#589)."""
        workspace = {
            "Cargo.toml": '[workspace]\nmembers = ["a"]\n\n[workspace.lints.rust]\nrust_2018_idioms = "warn"\n',
            "a/src/lib.rs": "",
            **github_job("ubuntu-latest", "cargo test --workspace"),
        }
        crate = '[package]\nname = "a"\n'
        for manifest, status in ((crate, Status.WARN), (f"{crate}[lints]\nworkspace = true\n", Status.PASS)):
            with self.subTest(manifest=manifest):
                self.assertEqual(self._run({**workspace, "a/Cargo.toml": manifest}).status, status)

    def test_lints_reach_their_own_package_and_cargo_configuration_every_package_below(self) -> None:
        """A package's `[lints]` miss a nested package; `.cargo/config.toml` above both reaches it, as does its
        lowering."""
        files = {
            "Cargo.toml": '[package]\nname = "app"\n\n[lints.rust]\nrust_2018_idioms = "warn"\n',
            "src/lib.rs": "",
            "tool/Cargo.toml": '[package]\nname = "tool"\n',
            "tool/src/main.rs": "",
            **github_job("ubuntu-latest", "cargo test"),
        }
        result = self._run(files)
        self.assertEqual(result.status, Status.WARN)
        self.assertIn(
            "tool: an allow-by-default lint group is found but reaches none of the Rust files in tool", result.details
        )
        config = {".cargo/config.toml": '[build]\nrustflags = ["-W", "rust_2018_idioms"]\n'}
        self.assertEqual(self._run({**files, **config}).status, Status.PASS)
        lowered = self._run({**files, "tool/src/main.rs": "#![allow(warnings)]\n"})
        self.assertIn("tool: rustc's default warnings: missing in tool/src/main.rs", lowered.details)
        # The other package keeps its defaults.
        self.assertTrue(lowered.message.startswith("the root: strict Rust warning settings are enabled"), lowered)

    def test_without_a_package_read_the_defaults_reach_all_the_code_unless_lowered(self) -> None:
        files = {"Cargo.toml": "", "src/main.rs": "", **github_job("ubuntu-latest", "cargo test")}
        with temp_project(files) as root:
            [answer] = warning_answers("Rust", make_context(root).facts).units
        self.assertEqual(answer.compiled[0].found, (("rustc's default warnings", ("CI",)),))
        lowered = self._run({**files, "src/main.rs": "#![allow(warnings)]\n"})
        self.assertIn("rustc's default warnings: missing in src/main.rs", lowered.details)
        # Another build's targets are no crates.
        cmake = {"CMakeLists.txt": "project(p C)\nadd_library(c c.c)\n", "c.c": "", **files}
        with temp_project(cmake) as root:
            [beside] = warning_answers("Rust", make_context(root).facts).units
        self.assertEqual(beside.compiled[0].found, (("rustc's default warnings", ("CI",)),))


class MixedLanguageCompilerWarningsTests(unittest.TestCase):
    def test_every_language_needs_strict_warnings_and_findings_are_labelled(self) -> None:
        result = run_as(self, compiler_warnings, dict(WELL_CONFIGURED), CXX, PYTHON)
        self.assertEqual(result.status, Status.FAIL)
        self.assertTrue(result.message.startswith("C++: strict compiler warning flags are enabled: -Wall"))
        missing = "; Python: no Python warning settings found; enable at least the test run's default warnings, -X dev"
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
