"""What the validator shows of a project without judging it (upstream #412): the "About the project" details."""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar

from project_validator.about import Detail, about
from project_validator.about.discovery import discovery
from project_validator.analysis import analyse
from project_validator.views import html, text
from tests.support import github_job, json_output, make_context, temp_project
from tests.test_cli import run_cli

WORKFLOW = ".github/workflows/ci.yml"


def _about(files: Mapping[str, str]) -> tuple[Detail, ...]:
    with temp_project(files) as root:
        return about(make_context(root))


def _versions(files: Mapping[str, str]) -> dict[str, Detail]:
    return {detail.subject: detail for detail in _about(files) if detail.group == "Versions"}


def _python_ci(*versions: str) -> dict[str, str]:
    steps = [{"uses": "actions/setup-python@v5", "with": {"python-version": "${{ matrix.python }}"}}, {"run": "pytest"}]
    job = {"runs-on": "ubuntu-latest", "strategy": {"matrix": {"python": list(versions)}}, "steps": steps}
    return {WORKFLOW: json.dumps({"jobs": {"test": job}})}


PYPROJECT = '[project]\nname = "app"\nrequires-python = "{}"\n'


class CouldAlsoUseTests(unittest.TestCase):
    def _suggested(self, files: Mapping[str, str]) -> set[str]:
        """What the project could also use: among the notes, not about it (#686)."""
        with temp_project(files) as root:
            return {detail.subject for detail in discovery(make_context(root).facts)}

    def test_a_practice_ci_runs_a_tool_for_is_not_suggested(self) -> None:
        suggested = self._suggested({"a.py": "", **github_job("ubuntu-latest", "X=1", "typos")})
        self.assertNotIn("spelling in code and comments", suggested)
        self.assertIn("commit message lint", suggested)

    def test_nothing_is_suggested_for_a_project_without_source_files(self) -> None:
        self.assertEqual(self._suggested({"README.md": "# x\n"}), set())

    def test_rust_thread_sanitizer_is_suggested_for_threaded_or_unsafe_crates(self) -> None:
        """#660: ThreadSanitizer is nightly-only for Rust, so a note, not a requirement."""
        manifest = '[package]\nname = "a"\nversion = "0.1.0"\n[dependencies]\n{} = "1"\n'
        safe, unsafe = "fn main() {}\n", "fn main() {\n    unsafe { f() }\n}\n"
        for dependency, code, suggested in (
            ("tokio", safe, True),
            ("crossbeam-channel", safe, True),
            ("serde", unsafe, True),
            ("serde", safe, False),
            ("serde", "// unsafe {\nfn main() {}\n", False),
        ):
            with self.subTest(dependency=dependency, code=code):
                found = self._suggested({"Cargo.toml": manifest.format(dependency), "src/main.rs": code})
                self.assertEqual("ThreadSanitizer for Rust" in found, suggested)

    def test_rust_thread_sanitizer_is_not_suggested_when_ci_runs_it(self) -> None:
        files = {"Cargo.toml": '[package]\nname = "a"\n[dependencies]\nrayon = "1"\n', "src/lib.rs": ""}
        ci = github_job("ubuntu-latest", "RUSTFLAGS=-Zsanitizer=thread cargo +nightly test -Zbuild-std")
        self.assertNotIn("ThreadSanitizer for Rust", self._suggested({**files, **ci}))
        self.assertNotIn(
            "ThreadSanitizer for Rust",
            self._suggested({"package.json": '{"dependencies": {"tokio": "1"}}', "a.js": ""}),
        )


class VersionsTest(unittest.TestCase):
    def test_python_shows_what_it_declares_and_pins_beside_what_ci_tests(self) -> None:
        found = _versions(
            {
                "pyproject.toml": PYPROJECT.format(">=3.10"),
                ".python-version": "3.12\n",
                "app.py": "",
                **_python_ci("3.10", "3.12"),
            }
        )["Python"]
        self.assertEqual(
            "supports >=3.10 (pyproject.toml); pins 3.12 (.python-version); CI tests Python versions 3.10, 3.12",
            found.text,
        )
        self.assertEqual(["3.10", "3.12"], found.data["tested"])
        self.assertIsNone(found.data["untested_minimum"])

    def test_the_oldest_version_declared_is_named_when_ci_does_not_test_it(self) -> None:
        found = _versions({"pyproject.toml": PYPROJECT.format(">=3.9"), "app.py": "", **_python_ci("3.12", "3.13")})[
            "Python"
        ]
        self.assertIn("the oldest supported, 3.9, is not tested", found.text)
        self.assertEqual("3.9", found.data["untested_minimum"])

    def test_the_oldest_version_is_not_compared_with_versions_that_are_not_numbers(self) -> None:
        found = _versions({"pyproject.toml": PYPROJECT.format(">=3.9"), "app.py": "", **_python_ci("3.x")})["Python"]
        self.assertNotIn("not tested", found.text)
        self.assertIsNone(found.data["untested_minimum"])

    def test_a_release_line_tested_covers_the_oldest_patch_release_supported(self) -> None:
        go = "module example.com/app\n\ngo 1.22.0\n"
        steps = [{"uses": "actions/setup-go@v5", "with": {"go-version": "1.22"}}, {"run": "go test ./..."}]
        workflow = json.dumps({"jobs": {"test": {"runs-on": "ubuntu-latest", "steps": steps}}})
        found = _versions({"go.mod": go, "main.go": "", WORKFLOW: workflow})["Go"]
        self.assertIn("CI tests Go versions 1.22", found.text)
        self.assertIsNone(found.data["untested_minimum"])

    def test_a_major_version_supported_is_covered_by_any_release_of_it_tested(self) -> None:
        package = json.dumps({"name": "app", "engines": {"node": ">=24"}})
        steps = [{"uses": "actions/setup-node@v4", "with": {"node-version": "24.18.0"}}, {"run": "npm test"}]
        workflow = json.dumps({"jobs": {"test": {"runs-on": "ubuntu-latest", "steps": steps}}})
        found = _versions({"package.json": package, "index.js": "", WORKFLOW: workflow})["JavaScript"]
        self.assertIn("24.18.0", found.text)
        self.assertIsNone(found.data["untested_minimum"])

    def test_the_same_declaration_in_several_packages_is_said_once(self) -> None:
        package = json.dumps({"name": "app", "engines": {"node": ">=18"}})
        files = {f"packages/{name}/package.json": package for name in ("a", "b", "c")}
        found = _versions({"package.json": package, **files, "index.js": ""})["JavaScript"]
        self.assertEqual("supports node >=18 (package.json and 3 more)", found.text.split("; ")[0])
        declared = found.data["declared"]
        self.assertIsInstance(declared, list)
        self.assertEqual(4, len(declared) if isinstance(declared, list) else 0)

    def test_a_language_ci_tests_without_declaring_a_version_says_so(self) -> None:
        found = _versions({"app.py": "", **_python_ci("3.12")})["Python"]
        self.assertEqual("declares no version; CI tests Python versions 3.12", found.text)

    def test_rust_shows_its_minimum_and_its_toolchain(self) -> None:
        found = _versions(
            {
                "Cargo.toml": '[package]\nname = "app"\nrust-version = "1.70"\n',
                "rust-toolchain.toml": '[toolchain]\nchannel = "1.75.0"\n',
                "src/main.rs": "",
            }
        )["Rust"]
        self.assertTrue(found.text.startswith("supports 1.70 (Cargo.toml); pins 1.75.0 (rust-toolchain.toml)"))

    def test_a_plain_rust_toolchain_file_pins_its_channel(self) -> None:
        found = _versions({"Cargo.toml": '[package]\nname = "app"\n', "rust-toolchain": "nightly\n", "src/main.rs": ""})
        self.assertIn("pins nightly (rust-toolchain)", found["Rust"].text)

    def test_go_shows_its_go_directive_and_toolchain(self) -> None:
        found = _versions({"go.mod": "module example.com/app\n\ngo 1.22\n\ntoolchain go1.22.3\n", "main.go": ""})
        self.assertIn("supports 1.22 (go.mod); pins 1.22.3 (go.mod)", found["Go"].text)

    def test_node_shows_its_engines_and_its_pinned_version(self) -> None:
        package = json.dumps({"name": "app", "engines": {"node": ">=18"}})
        found = _versions({"package.json": package, ".nvmrc": "v20\n", "index.js": ""})
        self.assertIn("supports node >=18 (package.json); pins v20 (.nvmrc)", found["JavaScript"].text)

    def test_cpp_shows_the_standard_its_build_sets(self) -> None:
        cmake = "project(app CXX)\nset(CMAKE_CXX_STANDARD 20)\nadd_executable(app main.cpp)\n"
        found = _versions({"CMakeLists.txt": cmake, "main.cpp": ""})
        self.assertTrue(found["C++"].text.startswith("supports C++20 (CMakeLists.txt)"))

    def test_cpp_shows_the_standard_a_target_requires(self) -> None:
        cmake = "project(app CXX)\nadd_executable(app main.cpp)\ntarget_compile_features(app PUBLIC cxx_std_17)\n"
        found = _versions({"CMakeLists.txt": cmake, "main.cpp": ""})
        self.assertTrue(found["C++"].text.startswith("supports C++17 (CMakeLists.txt)"))

    def test_meson_shows_its_standard_option(self) -> None:
        meson = "project('app', 'cpp', default_options: ['cpp_std=c++20'])\nexecutable('app', 'main.cpp')\n"
        found = _versions({"meson.build": meson, "main.cpp": ""})
        self.assertTrue(found["C++"].text.startswith("supports c++20 (meson.build)"))

    def test_only_the_products_own_languages_and_declarations_are_shown(self) -> None:
        found = _versions(
            {
                "pyproject.toml": PYPROJECT.format(">=3.10"),
                "app.py": "",
                "tests/fixtures/go_project/go.mod": "module example.com/fixture\n\ngo 1.21\n",
                "tests/fixtures/go_project/main.go": "",
                "tests/fixtures/py_project/.python-version": "3.8\n",
            }
        )
        self.assertEqual(["Python"], list(found))
        self.assertEqual("supports >=3.10 (pyproject.toml)", found["Python"].text.split("; ")[0])
        self.assertNotIn("3.8", found["Python"].text)

    def test_a_project_whose_only_code_is_tests_shows_their_language(self) -> None:
        found = _versions({"tests/test_app.py": "", **_python_ci("3.12")})
        self.assertEqual("declares no version; CI tests Python versions 3.12", found["Python"].text)

    def test_a_manifest_that_does_not_parse_declares_no_version(self) -> None:
        found = _versions({"pyproject.toml": "[project\nrequires-python = '>=3.10'\n", "app.py": ""})
        self.assertEqual({}, found)

    def test_a_project_that_declares_and_tests_nothing_shows_no_versions(self) -> None:
        self.assertEqual({}, _versions({"app.py": ""}))


def _group(files: Mapping[str, str], group: str) -> dict[str, Detail]:
    return {detail.subject: detail for detail in _about(files) if detail.group == group}


class SizeTest(unittest.TestCase):
    def test_each_language_shows_its_lines_by_role_and_its_tests_share(self) -> None:
        found = _group({"app.py": "a = 1\n" * 10, "tests/test_app.py": "b = 1\n" * 5, "README.md": "# app\n"}, "Size")
        self.assertEqual(["Python"], list(found))
        self.assertEqual(
            "15 lines: 10 in the product, 5 in tests (0.5\N{MULTIPLICATION SIGN} the product's lines)",
            found["Python"].text,
        )
        self.assertEqual({"product": 10, "test": 5}, found["Python"].data["lines"])

    def test_totals_are_written_with_thousands_separators(self) -> None:
        found = _group({"app.py": "a = 1\n" * 1200}, "Size")
        self.assertEqual("1,200 lines: 1,200 in the product", found["Python"].text)

    def test_languages_found_only_outside_the_product_are_shown_together(self) -> None:
        files = {"app.py": "a = 1\n", "tests/syntax/a.c": "int a;\n" * 3, "tests/syntax/b.hs": "a = 1\n" * 2}
        found = _group(files, "Size")
        self.assertEqual(["Python", "outside the product"], list(found))
        self.assertEqual("C: 3 lines in tests; Haskell: 2 lines in tests", found["outside the product"].text)

    def test_a_language_outside_the_product_in_several_roles_is_shown_by_role(self) -> None:
        files = {"app.py": "a = 1\n", "tests/a.c": "int a;\n" * 3, "examples/b.c": "int b;\n" * 2}
        found = _group(files, "Size")["outside the product"]
        self.assertEqual("C: 5 lines (2 in examples, 3 in tests)", found.text)

    def test_generated_code_is_counted_apart(self) -> None:
        generated = "// Generated by the protocol buffer compiler.  DO NOT EDIT!\n" + "int x;\n" * 9
        files = {"CMakeLists.txt": "project(app CXX)\n", "main.cpp": "int y;\n" * 10, "app.pb.cc": generated}
        found = _group(files, "Size")["C++"]
        self.assertEqual("20 lines: 20 in the product; 10 of them generated (protoc)", found.text)

    def test_formats_and_vendored_code_have_no_size(self) -> None:
        found = _group({"app.py": "a = 1\n", "data.json": "{}\n", "vendor/lib/lib.py": "c = 1\n"}, "Size")
        self.assertEqual(["Python"], list(found))
        self.assertEqual("1 line: 1 in the product", found["Python"].text)


CARGO = '[package]\nname = "app"\n\n[dependencies]\nserde = "1"\n'


class DependenciesTest(unittest.TestCase):
    def test_each_package_manager_shows_its_manifests_and_lockfile(self) -> None:
        found = _group({"Cargo.toml": CARGO, "Cargo.lock": "", "src/main.rs": ""}, "Dependencies")
        self.assertEqual("1 direct dependency, declared in Cargo.toml; locked by Cargo.lock", found["Cargo"].text)

    def test_a_manifest_without_a_lockfile_says_so(self) -> None:
        pyproject = '[project]\nname = "app"\ndependencies = ["requests"]\n'
        found = _group({"pyproject.toml": pyproject, "app.py": ""}, "Dependencies")
        self.assertEqual("1 direct dependency, declared in pyproject.toml; no lockfile", found["Python packages"].text)

    def test_each_manager_has_its_own_lockfile_and_one_only_tests_use_shows_nothing(self) -> None:
        pyproject = '[project]\nname = "app"\ndependencies = ["requests"]\n'
        both = {"Cargo.toml": CARGO, "Cargo.lock": "", "src/main.rs": "", "pyproject.toml": pyproject, "app.py": ""}
        found = _group(both, "Dependencies")
        self.assertEqual(found["Python packages"].text, "1 direct dependency, declared in pyproject.toml; no lockfile")
        tested = {"tests/fixture/Cargo.toml": CARGO, "pyproject.toml": pyproject, "app.py": ""}
        self.assertEqual(list(_group(tested, "Dependencies")), ["Python packages"])

    def test_the_direct_dependencies_are_counted_and_development_s_apart(self) -> None:
        pyproject = (
            '[project]\nname = "app"\ndependencies = ["requests>=2", "click"]\n'
            '[project.optional-dependencies]\ncli = ["rich"]\n'
            '[dependency-groups]\ndev = ["pytest", {include-group = "x"}]\n'
        )
        found = _group({"pyproject.toml": pyproject, "app.py": ""}, "Dependencies")["Python packages"]
        self.assertEqual(
            "3 direct dependencies and 1 for development, declared in pyproject.toml; no lockfile", found.text
        )
        self.assertEqual((["click", "requests", "rich"], ["pytest"]), (found.data["direct"], found.data["development"]))

    def test_a_workspace_s_own_packages_are_not_dependencies_and_repeats_count_once(self) -> None:
        root = '[workspace]\nmembers = ["a", "b"]\n'
        member = (
            '[package]\nname = "{}"\n[dependencies]\nserde = "1"\nb = {{ path = "../b" }}\n'
            '[dev-dependencies]\nproptest = "1"\n'
        )
        files = {"Cargo.toml": root, "a/Cargo.toml": member.format("a"), "b/Cargo.toml": member.format("b")}
        found = _group({**files, "Cargo.lock": "", "a/src/lib.rs": "", "b/src/lib.rs": ""}, "Dependencies")["Cargo"]
        self.assertTrue(found.text.startswith("1 direct dependency and 1 for development, declared in "), found.text)

    def test_each_manager_s_manifests_are_counted(self) -> None:
        cases = {
            "npm packages": {
                "index.js": "",
                "package.json": json.dumps(
                    {"dependencies": {"a": "1", "own": "workspace:*"}, "devDependencies": {"b": "1", "c": "1"}}
                ),
            },
            "Go modules": {
                "main.go": "",
                "go.mod": "module m\n\ngo 1.22\n\nrequire (\n\tgithub.com/a/a v1.0.0\n"
                "\tgithub.com/b/b v1.0.0 // indirect\n)\nreplace (\n\tgithub.com/d/d v1.0.0 => ../d\n)\n"
                "require github.com/c/c v1.0.0\n",
            },
            "Python packages": {"app.py": "", "requirements.txt": "-r base.txt\nflask==3.0\n# x\n\nsqlalchemy\n"},
        }
        expected = {"npm packages": (1, 2), "Go modules": (2, 0), "Python packages": (2, 0)}
        for manager, files in cases.items():
            with self.subTest(manager=manager):
                found = next(detail for detail in _about(files) if detail.group == "Dependencies")
                # A detail's data values are typed object.
                counts = (len(list(found.data["direct"])), len(list(found.data["development"])))  # type: ignore[call-overload]
                self.assertEqual(expected[manager], counts)

    def test_a_manifest_that_can_not_be_counted_leaves_the_count_out(self) -> None:
        files = {"setup.py": "setup(install_requires=['a'])\n", "requirements.txt": "b\n", "app.py": ""}
        found = _group(files, "Dependencies")["Python packages"]
        self.assertTrue(found.text.startswith("declared in "), found.text)

    def test_vendored_code_shows_how_much_and_where(self) -> None:
        files = {"app.py": "", "vendor/a/a.py": "", "vendor/a/b.py": "", "third_party/c/c.py": ""}
        found = _group(files, "Dependencies")["vendored code"]
        self.assertEqual("3 files in third_party/, vendor/", found.text)


class OtherHoldersTest(unittest.TestCase):
    """ChaiScript's Catch2 amalgamation, seasocks' wepoll, getopt and sha1 (#721): code another project holds is
    product until named vendored, so the report suggests naming it."""

    LICENSE = "Copyright (c) 2013-2017, Matt Godbolt\nAll rights reserved.\n\nRedistribution and use in source\n"
    HEADERS: ClassVar[dict[str, str]] = {
        "unittests/catch_amalgamated.cpp": "\n//      Copyright Catch2 Authors\n// SPDX-License-Identifier: BSL-1.0\n",
        "src/win32/wepoll.c": "/*\n * wepoll - epoll for Windows\n *\n * Copyright 2012-2020, Bert Belder <b@x.org>\n",
        "src/win32/win_getopt.h": "#pragma once\n/*\n * Copyright (c) 2002 Todd C. Miller <tm@example.com>\n */\n",
        "src/sha1/sha1.cpp": "/*\n *  sha1.cpp\n *\n *  Copyright (C) 1998, 2009\n *  Paul E. Jones <pj@example.com>\n",
    }
    OWN: ClassVar[dict[str, str]] = {
        "src/Server.cpp": "// Copyright (c) 2013-2017, Matt Godbolt\n// All rights reserved.\nint a;\n",
        "src/Other.cpp": "// Copyright 2015 Matt Godbolt (matt@example.com)\nint b;\n",
        "src/main.cpp": 'const char* about = "copyright Someone Else";\n',
        "src/Mixed.cpp": "// Copyright 2009 Jonathan Doe\n// Copyright 2010 Matt Godbolt\n",
    }

    def test_files_naming_another_copyright_holder_are_suggested_for_vendored(self) -> None:
        # A license file below the root names no holder of the project's.
        files = {
            "LICENSE": self.LICENSE,
            "src/win32/LICENSE": "Copyright 2012 Bert Belder\n",
            **self.HEADERS,
            **self.OWN,
        }
        found = _group(files, "Dependencies")["other copyright holders"]
        self.assertEqual(
            found.text,
            "4 files name a copyright holder the license does not: src/sha1/sha1.cpp (Paul E. Jones), "
            "src/win32/wepoll.c (Bert Belder), src/win32/win_getopt.h (Todd C. Miller) and 1 more; if they are "
            "another project's code, name them vendored in .project_validator.toml",
        )
        self.assertEqual(found.data["files"], sorted(self.HEADERS))

    def test_one_file_is_named_alone_with_each_of_its_holders(self) -> None:
        files = {
            "LICENSE": self.LICENSE,
            "src/a.cpp": "// Copyright 2009 Jane Roe\n// Copyright 2010 Rob Poe\nint a;\n",
        }
        found = _group(files, "Dependencies")["other copyright holders"]
        self.assertEqual(
            found.text,
            "1 file names a copyright holder the license does not: src/a.cpp (Jane Roe, Rob Poe); if it is another "
            "project's code, name it vendored in .project_validator.toml",
        )
        self.assertEqual(found.data, {"files": ["src/a.cpp"], "holders": {"src/a.cpp": ["Jane Roe", "Rob Poe"]}})

    def test_only_a_source_s_first_kilobyte_is_read_and_empty_files_are_passed(self) -> None:
        late = "int a;\n" * 200 + "// Copyright 2009 Jane Roe\n"
        files = {
            "LICENSE": self.LICENSE,
            "src/a.cpp": "",
            "src/b.cpp": "// Copyright 2009 Jane Roe\n",
            "src/c.cpp": late,
        }
        self.assertEqual(_group(files, "Dependencies")["other copyright holders"].data["files"], ["src/b.cpp"])

    def test_words_naming_no_one_are_not_shared(self) -> None:
        files = {
            "LICENSE": "Copyright (c) The Foo Authors\n",
            "src/a.cpp": "// Copyright The Bar Authors, Inc.\nint a;\n",
        }
        self.assertEqual(_group(files, "Dependencies")["other copyright holders"].data["files"], ["src/a.cpp"])

    def test_no_suggestion_without_a_holder_to_compare_or_for_vendored_code(self) -> None:
        self.assertNotIn(
            "other copyright holders", _group({"LICENSE": "MIT License\n", **self.HEADERS}, "Dependencies")
        )
        vendored = {f"third_party/{path}": text for path, text in self.HEADERS.items()}
        self.assertNotIn("other copyright holders", _group({"LICENSE": self.LICENSE, **vendored}, "Dependencies"))
        # The GPL's own notice names its author, not the project's holder (#721).
        gpl = "GNU GENERAL PUBLIC LICENSE\nVersion 3\n\nCopyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>\n"
        self.assertNotIn("other copyright holders", _group({"COPYING": gpl, **self.HEADERS}, "Dependencies"))


class LicencesTest(unittest.TestCase):
    def test_the_license_file_and_what_the_manifests_declare_are_shown_together(self) -> None:
        cargo = '[package]\nname = "app"\nlicense = "Apache-2.0"\n'
        found = _group({"LICENSE": MIT, "Cargo.toml": cargo, "src/main.rs": ""}, "Licences")
        self.assertEqual("LICENSE holds MIT; Cargo.toml declares Apache-2.0", found["the project"].text)

    def test_the_share_of_sources_with_an_spdx_header_is_shown(self) -> None:
        header = "# SPDX-License-Identifier: MIT\n"
        files = {"LICENSE": MIT, "a.py": header, "b.py": header, "c.py": "x = 1\n"}
        found = _group(files, "Licences")["the project"]
        self.assertEqual("LICENSE holds MIT; 2 of 3 source files carry an SPDX header", found.text)
        self.assertEqual({"MIT": 2}, found.data["headers"])

    def test_the_same_license_in_several_packages_is_said_once(self) -> None:
        cargo = '[package]\nname = "{}"\nlicense = "MIT"\n'
        files = {"LICENSE": MIT, "Cargo.toml": cargo.format("app"), "src/main.rs": ""}
        files |= {f"crates/{name}/LICENSE": MIT for name in ("a", "b")}
        files |= {f"crates/{name}/Cargo.toml": cargo.format(name) for name in ("a", "b")}
        found = _group(files, "Licences")["the project"]
        self.assertEqual("LICENSE and 2 more hold MIT; Cargo.toml and 2 more declare MIT", found.text)

    def test_one_source_with_an_spdx_header_is_said_in_the_singular(self) -> None:
        found = _group({"a.py": "# SPDX-License-Identifier: MIT\n", "b.py": "x = 1\n"}, "Licences")
        self.assertEqual("1 of 2 source files carries an SPDX header", found["the project"].text)

    def test_vendored_code_shows_its_own_licenses(self) -> None:
        found = _group({"app.py": "", "third_party/lib/LICENSE": MIT, "third_party/lib/lib.py": ""}, "Licences")
        self.assertEqual("third_party/lib/LICENSE holds MIT", found["vendored code"].text)

    def test_a_project_with_no_license_information_shows_none(self) -> None:
        self.assertEqual({}, _group({"app.py": ""}, "Licences"))


def _git(root: Path, *arguments: str, date: str = "2026-01-01T12:00:00+00:00", email: str = "a@example.com") -> None:
    environment = {
        **os.environ,
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_DATE": date,
        "GIT_AUTHOR_NAME": email.split("@")[0],
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": "c",
        "GIT_COMMITTER_EMAIL": "c@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    # Git from PATH, an argument list and no shell.
    subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True, env=environment)  # noqa: S603, S607


def _output(root: Path, *arguments: str) -> str:
    # Git from PATH, an argument list and no shell.
    found = subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True)  # noqa: S603, S607
    return found.stdout.strip()


def _commit(root: Path, date: str, email: str = "a@example.com") -> None:
    (root / "log.txt").write_text(f"{date} {email}\n", encoding="utf-8")
    _git(root, "add", "-A", date=date, email=email)
    _git(root, "commit", "-q", "-m", date, date=date, email=email)


# Commits: one in 2020, then four in the last year, three by one author.
COMMITS = (
    ("2020-03-01T12:00:00+00:00", "a@example.com"),
    ("2026-02-01T12:00:00+00:00", "a@example.com"),
    ("2026-05-01T12:00:00+00:00", "b@example.com"),
    ("2026-08-01T12:00:00+00:00", "a@example.com"),
    ("2026-11-01T12:00:00+00:00", "a@example.com"),
)


def _history(files: Mapping[str, str], tags: Mapping[str, int] = {}) -> dict[str, Detail]:
    """The History and Releases details of a checkout with `files`, `COMMITS` and their tags."""
    with temp_project(files) as root:
        _git(root, "init", "-q", "-b", "main")
        for index, (date, email) in enumerate(COMMITS):
            _commit(root, date, email)
            for tag, at in tags.items():
                if at == index:
                    _git(root, "tag", "-a", tag, "-m", tag, date=date)
        found = about(make_context(root))
    return {detail.group: detail for detail in found if detail.group in ("History", "Releases")}


def _said(detail: Detail) -> tuple[str, Mapping[str, object]]:
    return detail.subject, detail.data


class HistoryTest(unittest.TestCase):
    def test_the_history_shows_its_age_its_last_year_and_its_authors(self) -> None:
        found = _history({"app.py": ""})["History"]
        self.assertEqual(
            "5 commits since 2020-03-01, the last on 2026-11-01; 4 in the year before it, by 2 authors "
            "(the most active made 75% of them); none signed",
            found.text,
        )
        self.assertEqual(0.75, found.data["top_share"])

    def test_a_shallow_clone_does_not_guess_its_history(self) -> None:
        with temp_project({"app.py": ""}) as root:
            _git(root, "init", "-q", "-b", "main")
            for date, email in COMMITS:
                _commit(root, date, email)
            with temp_project({}) as parent:
                clone = parent / "clone"
                _git(parent, "clone", "-q", "--depth", "1", f"file://{root}", str(clone))
                found = {detail.group: detail for detail in about(make_context(clone))}
        self.assertEqual(
            "a shallow clone, holding 1 of its commits, the last on 2026-11-01: its history is not read",
            found["History"].text,
        )
        self.assertNotIn("Releases", found)

    def test_signed_commits_are_counted_without_checking_their_signatures(self) -> None:
        with temp_project({"app.py": ""}) as root:
            _git(root, "init", "-q", "-b", "main")
            _commit(root, "2026-10-01T12:00:00+00:00")
            tree = _output(root, "rev-parse", "HEAD^{tree}")
            parent = _output(root, "rev-parse", "HEAD")
            signature = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n -----END PGP SIGNATURE-----"
            stamp = "1793448000 +0000"
            raw = (
                f"tree {tree}\nparent {parent}\nauthor a <a@example.com> {stamp}\ncommitter c <c@example.com> {stamp}\n"
                f"{signature}\n\nsigned\n"
            )
            (root / "raw").write_bytes(raw.encode())  # bytes: no CRLF on Windows, which git rejects
            commit = _output(root, "hash-object", "-t", "commit", "-w", "raw")
            (root / "raw").unlink()
            _git(root, "update-ref", "refs/heads/main", commit)
            found = {detail.group: detail for detail in about(make_context(root))}["History"]
        self.assertTrue(found.text.endswith("; 50% of them signed"), found.text)

    def test_a_project_outside_a_checkout_has_no_history(self) -> None:
        self.assertEqual({}, {detail.group: detail for detail in _about({"app.py": ""}) if detail.group == "History"})

    def test_releases_show_the_latest_tag_and_how_often_they_come(self) -> None:
        found = _history({"app.py": ""}, {"v1.0.0": 1, "v1.1.0": 3, "v1.2.0": 4})["Releases"]
        self.assertEqual(
            "latest tag v1.2.0, of 2026-11-01; 3 version tags in the year before the last commit, a median of 136 days "
            "apart",
            found.text,
        )
        self.assertEqual(("the repository", {"latest": "v1.2.0", "date": "2026-11-01", "tags": 3}), _said(found))

    def test_one_version_tag_has_no_time_between_tags(self) -> None:
        found = _history({"app.py": ""}, {"v1.2.0": 4})["Releases"]
        self.assertEqual(
            "latest tag v1.2.0, of 2026-11-01; 1 version tag in the year before the last commit", found.text
        )

    def test_a_history_without_version_tags_says_so(self) -> None:
        found = _history({"app.py": ""}, {"nightly": 4})["Releases"]
        self.assertEqual(("no version tags", {"latest": None, "date": None, "tags": 0}), (found.text, found.data))

    def test_the_manifests_version_is_set_beside_the_latest_tags(self) -> None:
        cargo = '[package]\nname = "app"\nversion = "1.3.0"\n'
        found = _history({"Cargo.toml": cargo, "src/main.rs": ""}, {"v1.2.0": 4})["Releases"]
        self.assertIn("Cargo.toml says 1.3.0, not the latest tag's 1.2.0", found.text)

    def test_a_monorepos_packages_are_counted_after_its_top_manifests(self) -> None:
        cargo = '[package]\nname = "{}"\nversion = "{}"\n'
        files = {"Cargo.toml": cargo.format("app", "1.3.0"), "src/main.rs": ""}
        files |= {f"crates/{name}/Cargo.toml": cargo.format(name, "0.1.0") for name in ("a", "b", "c")}
        found = _history(files, {"v1.3.0": 4})["Releases"]
        self.assertTrue(
            found.text.endswith("; Cargo.toml says 1.3.0, the latest tag's; and 3 more packages"), found.text
        )

    def test_a_manifest_that_does_not_parse_says_no_version(self) -> None:
        found = _history({"Cargo.toml": "[package\nversion = '1.0.0'\n", "src/main.rs": ""}, {"v1.2.0": 4})["Releases"]
        self.assertNotIn("says", found.text)

    def test_a_manifest_at_the_latest_tags_version_says_so(self) -> None:
        pyproject = '[project]\nname = "app"\nversion = "1.2.0"\n'
        found = _history({"pyproject.toml": pyproject, "app.py": ""}, {"v1.2.0": 4})["Releases"]
        self.assertIn("pyproject.toml says 1.2.0, the latest tag's", found.text)


def _workflow(
    on: object, *steps: Mapping[str, object], name: str = "ci", runners: tuple[object, ...] = ("ubuntu-latest",)
) -> dict[str, str]:
    jobs = {f"job{index}": {"runs-on": runner, "steps": list(steps)} for index, runner in enumerate(runners)}
    return {f".github/workflows/{name}.yml": json.dumps({"on": on, "jobs": jobs})}


class ToolsTest(unittest.TestCase):
    def test_the_tools_ci_runs_are_listed_by_aspect(self) -> None:
        files = {
            "app.py": "",
            **_workflow(["push"], {"run": "ruff check ."}, {"run": "ruff format --check ."}, {"run": "pytest"}),
        }
        found = _group(files, "Tools")["CI"]
        self.assertEqual("format: ruff format; analysis: ruff check; test: pytest", found.text)

    def test_what_only_developers_run_is_no_tool_of_cis(self) -> None:
        # A Make target no CI command makes (upstream #737).
        files = {"app.py": "", "Makefile": "lint:\n\truff check .\n", **_workflow(["push"], {"run": "pytest"})}
        self.assertEqual("test: pytest", _group(files, "Tools")["CI"].text)
        self.assertNotIn("CI", _group({"app.py": "", "Makefile": "lint:\n\truff check .\n"}, "Tools"))


class InlineCommentsTest(unittest.TestCase):
    """Suppression comments per CI tool; those for non-bug lint rules cost nothing, so they are shown here."""

    def _tools(self, files: Mapping[str, str]) -> dict[str, Detail]:
        return _group({**files, **_workflow(["push"], {"run": "ruff check ."})}, "Tools")

    def test_comments_are_counted_by_whether_their_rules_find_bugs(self) -> None:
        code = "a = 1  # noqa: E501\nb = 2  # noqa: E501\nc = 3  # noqa: N802\nimport os  # noqa: F401\nd = 4  # noqa\n"
        found = self._tools({"app.py": code})["inline comments"]
        self.assertEqual(
            "ruff check: 3 turn off lint rules that find no bugs (E501 2 times, N802); "
            "2 turn off rules that find bugs (F401, every rule)",
            found.text,
        )
        self.assertEqual(
            {"ruff check": {"lint": {"E501": 2, "N802": 1}, "bugs": {"F401": 1, "*": 1}}}, found.data["tools"]
        )

    def test_one_comment_is_said_in_the_singular(self) -> None:
        found = self._tools({"app.py": "a = 1  # noqa: E501\n"})["inline comments"]
        self.assertEqual("ruff check: 1 turns off lint rules that find no bugs (E501)", found.text)

    def test_only_the_tools_ci_runs_are_shown(self) -> None:
        self.assertNotIn("inline comments", self._tools({"app.py": "a = 1  # pylint: disable=invalid-name\n"}))

    def test_a_project_without_such_comments_shows_nothing(self) -> None:
        self.assertNotIn("inline comments", self._tools({"app.py": "a = 1\n"}))

    def test_a_file_skipped_whole_has_no_inline_comments_to_count(self) -> None:
        files = {"app.py": "# pylint: skip-file\na = 1\n", **_workflow(["push"], {"run": "pylint app.py"})}
        self.assertNotIn("inline comments", _group(files, "Tools"))

    def test_every_suppression_is_listed_by_its_reason_identical_reasons_grouped(self) -> None:
        code = "a = 1  # noqa: E501 - a URL\nb = 2  # noqa: E501 - a URL\nc = 3  # noqa: N802\n"
        found = self._tools({"app.py": code})["ruff check suppression reasons"]
        self.assertEqual('"- a URL" (2: app.py:1, app.py:2); no reason (app.py:3)', found.text)
        self.assertEqual({"- a URL": ["app.py:1", "app.py:2"], "": ["app.py:3"]}, found.data["reasons"])

    def test_unsafe_rust_is_listed_with_its_safety_reasons(self) -> None:
        """#661: the compiler's suppressions show without a run of their own."""
        code = "fn f(p: *const u8) {\n    // SAFETY: p is valid\n    unsafe { *p };\n    unsafe { *p };\n}\n"
        found = _group({"Cargo.toml": "[package]\nname = 'a'\n", "src/lib.rs": code}, "Tools")
        self.assertEqual(
            'no reason (src/lib.rs:4); "p is valid" (src/lib.rs:3)', found["rustc suppression reasons"].text
        )
        self.assertEqual("rustc: 2 turn off rules that find bugs (unsafe block 2 times)", found["inline comments"].text)


class InlineToolTests(unittest.TestCase):
    """Each suppression is listed by the tool it silences, wherever CI runs that tool or one obeying it (#898)."""

    CRATE: ClassVar[dict[str, str]] = {"Cargo.toml": "[package]\nname = 'a'\n"}

    def test_an_unprefixed_allow_is_rustc_s_without_a_clippy_run(self) -> None:
        code = "#[allow(clippy::unwrap_used)]\nfn f() {}\n// Kept for the FFI.\n#[allow(dead_code)]\nfn g() {}\n"
        found = _group({**self.CRATE, "src/lib.rs": code}, "Tools")
        shown = (
            found["inline comments"].text,
            found["rustc suppression reasons"].text,
            "clippy suppression reasons" in found,
        )
        self.assertEqual(
            shown, ("rustc: 1 turns off rules that find bugs (dead_code)", '"Kept for the FFI." (src/lib.rs:4)', False)
        )

    def test_with_a_clippy_run_each_is_its_own_tool_s(self) -> None:
        code = "#[allow(clippy::unwrap_used)]\nfn f() {}\n#[allow(dead_code)]\nfn g() {}\n"
        files = {**self.CRATE, "src/lib.rs": code, **_workflow(["push"], {"run": "cargo clippy"})}
        found = _group(files, "Tools")
        self.assertEqual(
            (found["clippy suppression reasons"].text, found["rustc suppression reasons"].text),
            ("no reason (src/lib.rs:1)", "no reason (src/lib.rs:3)"),
        )

    def test_a_tool_obeying_another_s_markers_lists_them(self) -> None:
        files = {"app.py": "x: int = 'a'  # type: ignore[assignment]\n", **_workflow(["push"], {"run": "pyright"})}
        found = _group(files, "Tools")
        self.assertEqual(found["mypy suppression reasons"].text, "no reason (app.py:1)")


class PinnedToolTest(unittest.TestCase):
    def _tools(self, files: Mapping[str, str]) -> str:
        return _group({"app.py": "", **files}, "Tools")["CI"].text

    def test_a_pre_commit_hook_s_rev_is_its_tool_s_version(self) -> None:
        config = (
            "repos:\n- repo: https://github.com/astral-sh/ruff-pre-commit\n  rev: v0.6.9\n  hooks:\n"
            "  - id: ruff\n  - id: ruff-format\n"
        )
        found = self._tools(
            {".pre-commit-config.yaml": config, **_workflow(["push"], {"run": "pre-commit run --all-files"})}
        )
        self.assertIn("format: ruff format 0.6.9", found)
        self.assertIn("analysis: ruff check 0.6.9", found)

    def test_an_exact_requirement_pins_and_a_range_does_not(self) -> None:
        files = {
            "requirements-dev.txt": "mypy==1.11.2\npytest>=8\n",
            **_workflow(["push"], {"run": "mypy ."}, {"run": "pytest"}),
        }
        found = self._tools(files)
        self.assertIn("mypy 1.11.2", found)
        self.assertIn("test: pytest", found)
        self.assertNotIn("pytest 8", found)

    def test_an_exact_package_json_dependency_pins(self) -> None:
        files = {
            "index.js": "",
            "package.json": json.dumps({"devDependencies": {"eslint": "9.1.0", "prettier": "^3.3.0"}}),
            **_workflow(["push"], {"run": "npx eslint ."}, {"run": "npx prettier --check ."}),
        }
        found = self._tools(files)
        self.assertIn("eslint 9.1.0", found)
        self.assertNotIn("prettier 3", found)

    def test_ci_s_install_commands_and_action_versions_pin(self) -> None:
        files = {
            "main.go": "",
            "go.mod": "module example.com/m\n\ngo 1.22\n",
            **_workflow(
                ["push"],
                {"run": "pip install black==24.8.0 && black --check ."},
                {"uses": "golangci/golangci-lint-action@v6", "with": {"version": "v1.59.1"}},
            ),
        }
        found = self._tools(files)
        self.assertIn("black 24.8.0", found)
        self.assertIn("golangci-lint 1.59.1", found)

    def test_two_versions_of_one_tool_are_both_named(self) -> None:
        files = {
            "requirements-dev.txt": "mypy==1.11.2\n",
            **_workflow(["push"], {"run": "pip install mypy==1.10.0 && mypy ."}),
        }
        self.assertIn("mypy 1.10.0 or 1.11.2", self._tools(files))


class CiShapeTest(unittest.TestCase):
    def test_the_triggers_forks_and_platforms_are_shown(self) -> None:
        files = {
            "app.py": "",
            **_workflow(
                {"push": {}, "pull_request": {}, "schedule": [{"cron": "0 0 * * 0"}]},
                {"run": "pytest"},
                runners=("ubuntu-latest", "macos-latest", "windows-latest"),
            ),
        }
        found = _group(files, "CI")["the CI"]
        self.assertEqual(
            "runs on pull_request, push, schedule; pull requests from forks run it; "
            "3 jobs on 3 OSes (linux, macos, windows) and 2 architectures (arm64, x64)",
            found.text,
        )
        self.assertEqual(["arm64", "x64"], found.data["architectures"])

    def test_each_runner_s_architecture_is_read_from_its_label(self) -> None:
        runners = ("ubuntu-24.04-arm", "ubuntu-latest", "macos-13", "macos-15", "windows-11-arm")
        found = _group({"app.py": "", **_workflow(["push"], {"run": "pytest"}, runners=runners)}, "CI")["the CI"]
        self.assertIn("5 jobs on 3 OSes (linux, macos, windows) and 2 architectures (arm64, x64)", found.text)

    def test_a_self_hosted_runner_s_architecture_is_its_label_s_or_unknown(self) -> None:
        runners = (["self-hosted", "linux", "ARM64"], ["self-hosted", "linux"])
        found = _group({"app.py": "", **_workflow(["push"], {"run": "pytest"}, runners=runners)}, "CI")["the CI"]
        self.assertIn("2 jobs on 1 OS (linux) and 1 architecture (arm64)", found.text)
        alone = _group({"app.py": "", **_workflow(["push"], {"run": "pytest"}, runners=(["self-hosted"],))}, "CI")
        self.assertNotIn("architecture", alone["the CI"].text)

    def test_ci_that_never_runs_on_a_pull_request_says_forks_do_not_run_it(self) -> None:
        found = _group({"app.py": "", **_workflow(["push"], {"run": "pytest"})}, "CI")["the CI"]
        self.assertIn("pull requests from forks do not run it", found.text)


class PublishingTest(unittest.TestCase):
    def test_trusted_publishing_to_pypi_is_shown(self) -> None:
        step = {"uses": "pypa/gh-action-pypi-publish@release/v1"}
        found = _group({"app.py": "", **_workflow(["release"], step, name="release")}, "Publishing")
        self.assertEqual(
            "by pypa/gh-action-pypi-publish (.github/workflows/release.yml), with trusted publishing",
            found["PyPI"].text,
        )

    def test_a_token_is_not_trusted_publishing(self) -> None:
        step = {"uses": "pypa/gh-action-pypi-publish@release/v1", "with": {"password": "${{ secrets.PYPI }}"}}
        found = _group({"app.py": "", **_workflow(["release"], step, name="release")}, "Publishing")
        self.assertEqual(
            "by pypa/gh-action-pypi-publish (.github/workflows/release.yml), with a token", found["PyPI"].text
        )

    def test_npm_with_provenance_and_an_sbom_are_shown(self) -> None:
        steps = ({"run": "npm publish --provenance"}, {"uses": "anchore/sbom-action@v0"})
        found = _group({"index.js": "", **_workflow(["release"], *steps, name="release")}, "Publishing")
        self.assertEqual("by npm publish (.github/workflows/release.yml), with provenance", found["npm"].text)
        self.assertEqual("an SBOM by anchore/sbom-action (.github/workflows/release.yml)", found["attestations"].text)

    def test_a_publishing_command_is_shown_without_saying_how(self) -> None:
        found = _group(
            {"app.py": "", **_workflow(["release"], {"run": "twine upload dist/*"}, name="release")}, "Publishing"
        )
        self.assertEqual("by twine upload (.github/workflows/release.yml)", found["PyPI"].text)

    def test_an_image_pushed_with_provenance_and_an_sbom_is_shown(self) -> None:
        inputs = {"push": "true", "provenance": "mode=max", "sbom": "true"}
        step = {"uses": "docker/build-push-action@v6", "with": inputs}
        found = _group({"app.py": "", **_workflow(["release"], step, name="release")}, "Publishing")
        self.assertEqual(
            "by docker/build-push-action (.github/workflows/release.yml), with provenance and an SBOM",
            found["a container registry"].text,
        )

    def test_an_image_pushed_by_a_command_is_shown(self) -> None:
        found = _group(
            {"app.py": "", **_workflow(["release"], {"run": "docker push app:1"}, name="release")}, "Publishing"
        )
        self.assertEqual("by docker push (.github/workflows/release.yml)", found["a container registry"].text)

    def test_an_image_built_but_not_pushed_is_not_published(self) -> None:
        step = {"uses": "docker/build-push-action@v6", "with": {"push": "false"}}
        self.assertEqual({}, _group({"app.py": "", **_workflow(["push"], step)}, "Publishing"))

    def test_a_project_that_publishes_nothing_shows_no_publishing(self) -> None:
        self.assertEqual({}, _group({"app.py": "", **_workflow(["push"], {"run": "pytest"})}, "Publishing"))


class DocumentsTest(unittest.TestCase):
    def test_the_project_documents_and_the_docs_generator_are_shown(self) -> None:
        files = {
            "app.py": "",
            "mkdocs.yml": "site_name: app\n",
            "docs/index.md": "# app\n",
            "CHANGELOG.md": "# Changelog\n\n## [Unreleased]\n\n## [1.2.0] - 2026-01-01\n\n- First.\n",
            ".github/CONTRIBUTING.md": "# Contributing\n",
            ".github/ISSUE_TEMPLATE/bug.yml": "name: Bug\n",
            ".github/ISSUE_TEMPLATE/feature.yml": "name: Feature\n",
            ".github/pull_request_template.md": "## What\n",
        }
        found = _group(files, "Documents")["the project"]
        self.assertEqual(
            "docs built with MkDocs; CHANGELOG.md, its latest entry 1.2.0; .github/CONTRIBUTING.md; 2 issue templates; "
            "a pull request template; no CODEOWNERS",
            found.text,
        )

    def test_an_issue_choosers_settings_are_no_template(self) -> None:
        files = {
            "app.py": "",
            ".github/ISSUE_TEMPLATE/bug.yml": "name: Bug\n",
            ".github/ISSUE_TEMPLATE/config.yml": "x: 1\n",
        }
        self.assertTrue(_group(files, "Documents")["the project"].text.startswith("1 issue template; "))

    def test_a_doxyfile_is_a_docs_generator(self) -> None:
        found = _group({"main.c": "", "Doxyfile": "PROJECT_NAME = app\n"}, "Documents")["the project"]
        self.assertTrue(found.text.startswith("docs built with Doxygen; "), found.text)


MIT = """MIT License

Copyright (c) 2026 Someone

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction.
"""

SHOWN = {"pyproject.toml": PYPROJECT.format(">=3.10"), "app.py": "", **_python_ci("3.10", "3.12")}
LINE = "Versions (Python): supports >=3.10 (pyproject.toml); CI tests Python versions 3.10, 3.12"


class ViewsTest(unittest.TestCase):
    def test_the_text_report_shows_the_details_after_what_was_detected(self) -> None:
        with temp_project(SHOWN) as root:
            shown = text.render(analyse(make_context(root), ()))
        self.assertIn("About the project (shown, never judged):\n  " + LINE, shown)
        self.assertLess(shown.index("Detected:"), shown.index("About the project"))

    def test_the_html_report_shows_the_details_in_their_own_card(self) -> None:
        with temp_project(SHOWN) as root:
            shown = html.render(analyse(make_context(root), ()))
        self.assertIn('id="about"', shown)
        self.assertIn("supports &gt;=3.10 (pyproject.toml)", shown)

    def test_the_json_results_hold_the_details_under_about(self) -> None:
        with temp_project(SHOWN) as root:
            _code, output, _errors = run_cli("--format", "json", "--only", "coverage", str(root))
        found = json.loads(output)
        json_output(output, "results")
        versions = [detail for detail in found["about"] if detail["group"] == "Versions"]
        self.assertEqual(["3.10", "3.12"], versions[0]["data"]["tested"])

    def test_a_project_with_nothing_to_show_has_no_section(self) -> None:
        with temp_project({"README.md": "# app\n"}) as root:
            self.assertNotIn("About the project", text.render(analyse(make_context(root), ())))


if __name__ == "__main__":
    unittest.main()
