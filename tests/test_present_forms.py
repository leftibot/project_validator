"""Gates in forms the validator did not read (upstream #487): never ask to add them; if unseen, say how to show them."""

from __future__ import annotations

import unittest

from emptyproof.analysis import analyse
from emptyproof.checks.license import license_
from emptyproof.checks.warnings_as_errors import warnings_as_errors
from emptyproof.core import Result, Status
from emptyproof.plugins import discover
from tests.checks.test_license import APACHE, MIT
from tests.support import github_job, make_context, run_check, run_in_layout, temp_project

# bubbletea's CI calls charmbracelet/meta's reusable workflows, which run gofmt, go vet, golangci-lint, govulncheck.
BUBBLETEA_CI = """\
    on: push
    jobs:
      build:
        uses: charmbracelet/meta/.github/workflows/build.yml@main
      lint:
        uses: charmbracelet/meta/.github/workflows/lint.yml@main
"""

# google/gson's maven-compiler-plugin: javac's warnings fail the build.
GSON_COMPILER = """\
<project><build><plugins>
  <plugin>
    <groupId>org.apache.maven.plugins</groupId>
    <artifactId>maven-compiler-plugin</artifactId>
    <configuration>
      <release>8</release>
      <failOnWarning>true</failOnWarning>
      <compilerArgs><arg>-Xlint:all,-options</arg></compilerArgs>
    </configuration>
  </plugin>
</plugins></build></project>
"""
# maven-dependency-plugin's failOnWarning is about dependencies, not javac's warnings.
DEPENDENCY_ANALYZE = """\
<project><build><plugins>
  <plugin>
    <artifactId>maven-compiler-plugin</artifactId>
  </plugin>
  <plugin>
    <artifactId>maven-dependency-plugin</artifactId>
    <configuration><failOnWarning>true</failOnWarning></configuration>
  </plugin>
</plugins></build></project>
"""


class RemoteWorkflowsTests(unittest.TestCase):
    def test_unread_remote_workflows_are_advised_to_be_read_not_replaced(self) -> None:
        # bubbletea: the top next steps asked to add gofmt, go vet, golangci-lint and govulncheck. Each unread workflow
        # is now one next step, asking to fetch it (upstream #586).
        files = {
            "go.mod": "module example.com/tea\n\nrequire example.com/lib v1.0.0\n",
            "tea.go": "package tea\n",
            ".github/workflows/build.yml": BUBBLETEA_CI,
        }
        with temp_project(files) as root:
            found = analyse(make_context(root), discover().checks).score
        if found is None:
            self.fail("not scored")
        for check in ("code-formatting", "static-analysis", "dependency-audit"):
            with self.subTest(check=check):
                steps = found.steps_for(check)
                self.assertTrue(steps)
                self.assertEqual({step.hint for step in steps}, {"pass --fetch to read it"})
                self.assertTrue(all("charmbracelet/meta/.github/workflows/" in step.unread for step in steps))


class MavenTests(unittest.TestCase):
    def test_maven_compiler_plugin_fail_on_warning_treats_warnings_as_errors(self) -> None:
        # gson: the top next step was warnings-as-errors.
        result = run_in_layout(self, "Maven Java", warnings_as_errors, {"pom.xml": GSON_COMPILER})
        self.assertEqual(result, Result.passed("warnings are treated as errors with failOnWarning"))

    def test_another_plugins_fail_on_warning_does_not(self) -> None:
        result = run_in_layout(self, "Maven Java", warnings_as_errors, {"pom.xml": DEPENDENCY_ANALYZE})
        self.assertEqual(result.status, Status.FAIL)


class FlutterTests(unittest.TestCase):
    def _run(self, command: str) -> Status:
        files = {"pubspec.yaml": "name: table\n", "lib/table.dart": "void main() {}\n", **github_job("x", command)}
        with temp_project(files) as root:
            return warnings_as_errors.run(make_context(root)).status

    def test_flutter_analyze_fails_on_infos_and_warnings_by_default(self) -> None:
        # `flutter analyze` fails on infos and warnings by default.
        self.assertEqual(self._run("flutter analyze"), Status.PASS)
        self.assertEqual(self._run("flutter analyze --no-fatal-infos"), Status.FAIL)
        self.assertEqual(self._run("flutter analyze --no-fatal-warnings"), Status.FAIL)
        # `dart analyze` fails on warnings, but not on infos (the lints' level), unless told.
        self.assertEqual(self._run("dart analyze"), Status.FAIL)


class LicenseMetadataTests(unittest.TestCase):
    def test_a_license_declared_in_metadata_alone_warns_naming_the_file(self) -> None:
        # skimr: `License: GPL-3` in DESCRIPTION (the R convention) and no license file failed license.
        cases = {
            "DESCRIPTION": ("Package: skimr\nVersion: 2.1\nLicense: GPL-3\n", "GPL-3.0-only"),
            "mix.exs": (
                'defmodule Crawler.Mixfile do\n  defp package do\n    [licenses: ["MIT"]]\n  end\nend\n',
                "MIT",
            ),
            "package.json": ('{"name": "x", "license": "ISC"}\n', "ISC"),
            "Cargo.toml": ('[package]\nname = "x"\nlicense = "MIT OR Apache-2.0"\n', "MIT OR Apache-2.0"),
            "pyproject.toml": ("[project]\nname = 'x'\nlicense = 'BSD-3-Clause'\n", "BSD-3-Clause"),
        }
        for manifest, (text, declared) in cases.items():
            with self.subTest(manifest=manifest):
                result = run_check(license_, {manifest: text})
                self.assertEqual(result.status, Status.WARN, result)
                self.assertEqual(result.message, f"no license file; {manifest} declares {declared}, without its text")
                self.assertIn(manifest, result.details)

    def test_rs_note_of_bundled_components_is_not_the_packages_license(self) -> None:
        # targets: `License: MIT + file LICENSE`, with a bundled Apache-2.0 licence in LICENSE.note.
        files = {
            "DESCRIPTION": "Package: targets\nLicense: MIT + file LICENSE\n",
            "LICENSE": "YEAR: 2026\nCOPYRIGHT HOLDER: Eli Lilly and Company\n",
            "LICENSE.md": MIT,
            "LICENSE.note": f"The targets package includes components from other packages.\n\n{APACHE}",
        }
        self.assertEqual(run_check(license_, files).status, Status.PASS)

    def test_r_license_names_are_read_as_spdx(self) -> None:
        for field, declared in (
            ("MIT + file LICENSE", "MIT"),
            ("MPL-2.0 | file LICENSE", "MPL-2.0"),
            ("GPL (>= 2)", "GPL-2.0-or-later"),
            ("Apache License (== 2.0)", "Apache-2.0"),
        ):
            with self.subTest(field=field):
                result = run_check(license_, {"DESCRIPTION": f"Package: x\nLicense: {field}\n"})
                self.assertEqual(result.message, f"no license file; DESCRIPTION declares {declared}, without its text")


if __name__ == "__main__":
    unittest.main()
