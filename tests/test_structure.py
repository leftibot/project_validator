from __future__ import annotations

import unittest
from typing import Any, cast
from unittest import mock

from project_validator.core import Check, Context, Options, Project, Result, Status
from project_validator.ecosystems import C_AND_CXX, C_FAMILY, isolated_registry, register
from project_validator.facts.structure import SourceFile
from project_validator.named import read_named
from project_validator.plugins import discover
from project_validator.runner import run_check
from project_validator.words import together
from tests.support import (
    C_FAMILY_LAYOUTS,
    CI_FILES,
    CONTENT_CHECKS,
    FIXTURES,
    FORMAT_ECOSYSTEM,
    OTHER_LANGUAGE_LAYOUTS,
    PROJECT_LAYOUTS,
    UNRECOGNISED_LAYOUTS,
    layout_project,
    make_context,
    temp_project,
)

GITHUB_CI = """\
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: cargo test
"""


def _check(name: str, languages: frozenset[str] = frozenset()) -> Check:
    return Check(
        name=name, description=name, run=lambda context: Result.passed("ran"), languages_from=lambda: languages
    )


class ProjectStructureTests(unittest.TestCase):
    def test_a_cmake_project_builds_the_languages_it_enables(self) -> None:
        structure = make_context(FIXTURES / "well_configured_cpp").structure
        self.assertEqual(structure.languages, frozenset({"C++"}))
        self.assertEqual(structure.build_systems, frozenset({"CMake"}))
        self.assertEqual(structure.ci_providers, ("GitHub Actions",))
        self.assertTrue(structure.ci_jobs)

    def test_every_layout_is_mapped_with_every_ci_provider(self) -> None:
        for layout in PROJECT_LAYOUTS:
            for provider, path in CI_FILES.items():
                with layout_project(self, layout, {path: "jobs: {}\n"}, ci=provider) as root:
                    structure = make_context(root).structure
                    self.assertEqual(structure.languages, layout.languages)
                    self.assertLessEqual(layout.formats, structure.formats)
                    self.assertEqual(structure.build_systems, layout.build_systems)
                    self.assertEqual(structure.ci_providers, (provider,))
                    self.assertEqual(structure.ci_files, (path,))

    def test_every_layout_is_mapped_without_ci(self) -> None:
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout) as root:
                structure = make_context(root).structure
                self.assertEqual(structure.languages, layout.languages)
                self.assertLessEqual(layout.formats, structure.formats)
                self.assertEqual((structure.ci_providers, structure.ci_files, structure.ci_jobs), ((), (), ()))

    def test_build_files_name_their_languages(self) -> None:
        cases = {
            "Cargo.toml": ({"Rust"}, {"Cargo"}),
            "pyproject.toml": ({"Python"}, {"Python packaging"}),
            "setup.py": ({"Python"}, {"Python packaging"}),
            "meson.build": (set(), {"Meson"}),
        }
        for build_file, (languages, build_systems) in cases.items():
            with self.subTest(build_file), temp_project({build_file: ""}) as root:
                structure = make_context(root).structure
                self.assertEqual(structure.languages, languages)
                self.assertEqual(structure.build_systems, build_systems)

    def test_meson_languages_come_from_the_project_declaration(self) -> None:
        cases = {
            "project('demo', 'rust')": {"Rust"},
            "project('demo', ['c', 'cpp'], version: '1.0')": set(C_AND_CXX),
            "project(\n  'demo', # 'c'\n  'cpp',\n  default_options: ['cpp_std=c++20'],\n)": {"C++"},
            "project('demo', version: run_command('cat', 'VERSION').stdout())": set(),
            "project()": set(),
        }
        for declaration, languages in cases.items():
            with self.subTest(declaration), temp_project({"meson.build": declaration, "sub/meson.build": ""}) as root:
                self.assertEqual(make_context(root).structure.languages, languages)

    def test_source_files_name_their_languages(self) -> None:
        files = {"src/main.rs": "", "tools/gen.py": "", "lib/a.c": "", "lib/b.hpp": "", "lib/ambiguous.h": ""}
        with temp_project(files) as root:
            self.assertEqual(make_context(root).structure.languages, {"Rust", "Python", "C", "C++"})

    def test_a_binary_file_is_no_source_whatever_its_suffix(self) -> None:
        """A binary `.mts` file is an MPEG transport stream, not a TypeScript module (upstream #483)."""
        files: dict[str, str | bytes] = {"src/main.rs": "", "t/images/MPEG.mts": b"G@\x00\x10\x00\x00\xb0\r\x00"}
        with temp_project(files) as root:
            self.assertEqual(make_context(root).structure.languages, {"Rust"})
        # UTF-16 sources (common for PowerShell) hold NULs after the byte order mark.
        utf16: dict[str, str | bytes] = {"src/main.rs": "", "build.ps1": "Write-Host 'hi'\n".encode("utf-16")}
        with temp_project(utf16) as root:
            self.assertEqual(make_context(root).structure.languages, {"Rust", "PowerShell"})

    def test_a_build_tool_s_generated_wrapper_is_not_the_project_s_shell(self) -> None:
        """`mvnw` and `gradlew` are Maven's and Gradle's wrappers (upstream #483)."""
        files = {"pom.xml": "<project/>", "src/main/java/A.java": "class A {}\n", "mvnw": "#!/bin/sh\necho x\n"}
        files |= {"gradlew": "#!/usr/bin/env sh\nx\n", "gradlew.bat": "@echo off\n", "mvnw.cmd": "@echo off\n"}
        with temp_project(files) as root:
            self.assertEqual(make_context(root).structure.languages, {"Java"})
        with temp_project({**files, "bin/shop": "#!/bin/sh\necho shop\n"}) as root:
            self.assertEqual(make_context(root).structure.languages, {"Java", "Shell"})

    def test_a_package_of_a_native_binary_alone_is_no_javascript(self) -> None:
        """A per-platform package holding a prebuilt `.node` addon (upstream #483)."""
        stub = '{"name": "@shop/napi-darwin-arm64", "os": ["darwin"], "cpu": ["arm64"], '
        stub += '"main": "shop.darwin-arm64.node"}'
        files = {"Cargo.toml": "[package]\nname = 'shop'\n", "src/lib.rs": "", "npm/darwin-arm64/package.json": stub}
        with temp_project(files) as root:
            self.assertNotIn("JavaScript", make_context(root).structure.languages)
        javascript = '{"name": "@shop/js", "main": "index.js"}'
        with temp_project({**files, "npm/darwin-arm64/package.json": javascript}) as root:
            self.assertIn("JavaScript", make_context(root).structure.languages)

    def test_hidden_and_vendored_directories_are_not_mapped(self) -> None:
        files = {"Cargo.toml": "", ".venv/x.py": "", "node_modules/y.cpp": "", "target/CMakeCache.txt": ""}
        with temp_project(files) as root:
            self.assertEqual(make_context(root).structure.languages, {"Rust"})

    def test_cargo_build_output_is_not_mapped(self) -> None:
        generated = "debug/build/native-sys/out/generated.c"
        layouts = {
            "default target": {"Cargo.toml": "", "src/main.rs": "", f"target/{generated}": ""},
            "tagged target": {"Cargo.toml": "", "build-out/CACHEDIR.TAG": "", f"build-out/{generated}": ""},
        }
        for layout, files in layouts.items():
            with self.subTest(layout), temp_project(files) as root:
                self.assertEqual(make_context(root).structure.languages, {"Rust"})

    def test_every_layout_map_is_serialisable(self) -> None:
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout) as root:
                mapped = make_context(root).structure.as_dict()
                self.assertEqual(mapped["languages"], sorted(layout.languages))
                self.assertEqual(mapped["build_systems"], sorted(layout.build_systems))
                self.assertEqual(mapped["ci"], {"providers": [], "files": [], "jobs": []})

    def test_map_is_serialisable(self) -> None:
        mapped = make_context(FIXTURES / "well_configured_cpp").structure.as_dict()
        self.assertEqual(mapped["languages"], ["C++"])
        self.assertEqual(mapped["build_systems"], ["CMake"])
        ci = cast(dict[str, Any], mapped["ci"])
        self.assertEqual(
            ci["files"],
            [
                ".github/workflows/ci-lint.yml",
                ".github/workflows/ci.yml",
                ".github/workflows/codeql-analysis.yml",
                ".github/workflows/copy-paste-detection.yml",
            ],
        )
        job = ci["jobs"][0]
        self.assertEqual(set(job), {"name", "os", "compilers", "toolchains", "ecosystems", "configurations"})


class LanguageApplicabilityTests(unittest.TestCase):
    def test_c_family_checks_are_skipped_for_other_and_unrecognised_languages(self) -> None:
        for layout in (*OTHER_LANGUAGE_LAYOUTS, *UNRECOGNISED_LAYOUTS):
            with layout_project(self, layout, {".github/workflows/ci.yml": GITHUB_CI}) as root:
                result = run_check(_check("warnings", C_FAMILY), make_context(root))
                self.assertEqual(result.status, Status.SKIP)
                found = together(sorted(layout.languages)) or "a project of no recognised language"
                self.assertEqual(result.message, f"not applicable to {found}")

    def test_the_languages_a_check_is_not_asked_of_are_named_together(self) -> None:
        """#738: `JavaScript, Python and Shell`, as every label joins them."""
        with temp_project({"a.py": "x = 1\n", "b.sh": "echo hi\n", "c.js": "let x = 1;\n"}) as root:
            result = run_check(_check("warnings", C_FAMILY), make_context(root))
        self.assertEqual(result.message, "not applicable to JavaScript, Python and Shell")

    def test_c_family_checks_run_for_c_family_languages(self) -> None:
        for layout in C_FAMILY_LAYOUTS:
            with layout_project(self, layout) as root:
                self.assertEqual(run_check(_check("warnings", C_FAMILY), make_context(root)).status, Status.PASS)

    def test_language_agnostic_checks_always_run(self) -> None:
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout) as root:
                self.assertEqual(run_check(_check("generic"), make_context(root)).status, Status.PASS)

    def test_language_agnostic_checks_run_when_the_project_cannot_be_mapped(self) -> None:
        for layout in PROJECT_LAYOUTS:
            with (
                layout_project(self, layout) as root,
                mock.patch("project_validator.project_map.map_project", side_effect=RuntimeError("unparseable CI")),
            ):
                context = make_context(root)
                self.assertEqual(run_check(_check("generic"), context).status, Status.PASS)
                self.assertEqual(run_check(_check("cpp", C_FAMILY), context).status, Status.UNKNOWN)

    def test_checks_run_exactly_for_the_layouts_in_their_languages(self) -> None:
        for language in ("C", "C++", "Rust", "Python"):
            selected = _check(language, frozenset({language}))
            for layout in PROJECT_LAYOUTS:
                with layout_project(self, layout, language=language) as root:
                    applies = language in layout.languages
                    expected = Status.PASS if applies else Status.SKIP
                    self.assertEqual(run_check(selected, make_context(root)).status, expected)

    def test_builtin_checks_are_skipped_only_outside_their_languages(self) -> None:
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout, {".github/workflows/ci.yml": GITHUB_CI}) as root:
                context = make_context(root)
                for found in discover().checks:
                    if found.name == "schema-validation":
                        continue  # asked of files with a published schema, not of languages
                    # A format's check applies wherever its files are; the CI file added here is YAML.
                    expected = found.languages
                    outside = bool(expected) and not expected & (layout.languages | context.structure.formats)
                    skipped = outside or found.name in layout.skipped or found.name in CONTENT_CHECKS
                    self.assertEqual(run_check(found, context).status == Status.SKIP, skipped, found.name)

    def test_matching_checks_run(self) -> None:
        context = make_context(FIXTURES / "well_configured_cpp")
        self.assertEqual(run_check(_check("cpp", frozenset({"C++"})), context).status, Status.PASS)

    def test_a_check_of_a_format_runs_in_a_project_of_data_files_alone(self) -> None:
        """A format's files are judged by the format's checks; language checks skip, naming no format."""
        with isolated_registry(), temp_project({"src/a.wdata": ""}) as root:
            register(FORMAT_ECOSYSTEM)
            context = make_context(root)
            self.assertEqual(run_check(_check("w", frozenset({"WDATA"})), context).status, Status.PASS)
            skipped = run_check(_check("warnings", C_FAMILY), context)
            self.assertEqual(skipped, Result.skipped("not applicable to a project of no recognised language"))

    def test_only_language_agnostic_checks_run_when_no_language_is_recognised(self) -> None:
        with temp_project({"README.md": "", "src/main.odin": ""}) as root:
            context = make_context(root)
            self.assertEqual(run_check(_check("cpp", C_FAMILY), context).status, Status.SKIP)
            self.assertEqual(run_check(_check("generic"), context).status, Status.PASS)


class HiddenFolderTests(unittest.TestCase):
    """Rules §3, §4: code in hidden folders is judged, but for those that hold no project code (#810)."""

    def test_every_hidden_folder_but_tool_state_holds_sources(self) -> None:
        from project_validator.facts.structure import SourceFile

        files = dict.fromkeys(
            (
                ".travis/a.py",
                ".scripts/b.py",
                ".config/c.py",
                ".github/d.py",
                "src/e.py",
                "docs/.storybook/f.py",
                ".venv/lib/g.py",
                ".tox/py/h.py",
                "src/.mypy_cache/i.py",
            ),
            "print(1)\n",
        )
        with temp_project(files) as root:
            found = sorted(source.origin.path for source in make_context(root).facts.of(SourceFile))
        self.assertEqual(
            found, [".config/c.py", ".github/d.py", ".scripts/b.py", ".travis/a.py", "docs/.storybook/f.py", "src/e.py"]
        )


class TemplateTests(unittest.TestCase):
    def test_a_template_s_code_is_product_in_its_language(self) -> None:
        """Rules §4: templates are product in their target language (#811)."""
        from project_validator.facts.auxiliary import AuxiliaryCode

        with temp_project({"src/a.c": "int main(void) { return 0; }\n", "templates/gen.py": "print(1)\n"}) as root:
            context = make_context(root)
            [auxiliary] = context.facts.of(AuxiliaryCode)
            self.assertIn("Python", context.structure.languages)
            self.assertEqual(auxiliary.implied, ())


class SourceLinesTests(unittest.TestCase):
    def test_binary_formats_and_named_vendored_code_have_no_lines(self) -> None:
        files = {
            "src/a.py": "x = 1\ny = 2\n",
            "logo.png": "\x89PNG\r\n\x1a\n\n\n",
            "lib/dav.js": "var a\nvar b\n",
            ".project_validator.toml": '[vendored]\n"lib/dav.js" = "copy of tsdav 2.0.3"\n',
        }
        with temp_project(files) as root:
            context = Context(Project(root, named=read_named(root)), discover().providers, Options())
            sources = {source.path: source for source in context.facts.of(SourceFile)}
        self.assertEqual(
            {
                path: (source.role, source.lines)
                for path, source in sources.items()
                if path != ".project_validator.toml"
            },
            {"src/a.py": ("product", 2), "logo.png": ("product", 0), "lib/dav.js": ("vendored", 0)},
        )


class BuiltLanguageTests(unittest.TestCase):
    def test_a_tooling_build_file_s_languages_are_the_product_s(self) -> None:
        """Rules §3: tooling is product, so C that tools/CMakeLists.txt builds is not auxiliary for being only in
        tests (#861)."""
        from project_validator.facts.auxiliary import AuxiliaryCode

        files = {
            "src/main.py": "print(1)\n",
            "tests/check.c": "int main(void) { return 0; }\n",
            "tools/CMakeLists.txt": "project(t LANGUAGES C)\n",
        }
        with temp_project(files) as root:
            [auxiliary] = make_context(root).facts.of(AuxiliaryCode)
        self.assertEqual(auxiliary.implied, ())

    def test_a_build_file_in_test_data_makes_no_unit(self) -> None:
        """Test data is not judged, so its build files make no unit of their own (#714)."""
        files = {
            "pyproject.toml": "[project]\nname = 'a'\n",
            "src/a/__init__.py": "x = 1\n",
            "testdata/CMakeLists.txt": "project(x)\n",
            "tests/fixtures/bare_go/go.mod": "module example.com/bare\n",
        }
        with temp_project(files) as root:
            units = [unit.directory for unit in make_context(root).structure.units]
        self.assertEqual(units, ["."])

    def test_a_test_unit_s_build_file_s_languages_stay_auxiliary(self) -> None:
        """Only test units' build files are skipped (#861): C that tests/CMakeLists.txt builds is test code's."""
        from project_validator.facts.auxiliary import AuxiliaryCode

        files = {
            "src/main.py": "print(1)\n",
            "tests/check.c": "int main(void) { return 0; }\n",
            "tests/CMakeLists.txt": "project(t LANGUAGES C)\n",
        }
        with temp_project(files) as root:
            [auxiliary] = make_context(root).facts.of(AuxiliaryCode)
        self.assertIn("C", auxiliary.implied)


class ProjectFileTests(unittest.TestCase):
    def test_a_vendored_test_file_is_no_test_of_the_project(self) -> None:
        from project_validator.facts.testing import TestFile

        files = {
            "src/a.py": "def f():\n    return 1\n",
            "tests/test_a.py": "def test_a():\n    assert 1\n",
            "third_party/lib/tests/test_v.py": "def test_v():\n    assert 1\n",
        }
        with temp_project(files) as root:
            found = make_context(root).facts.of(TestFile)
        self.assertEqual([test.origin.path for test in found], ["tests/test_a.py"])
