"""The linter claims #880 changed, called directly: mutmut maps no test to code that runs at import (`lints`,
`_without`), nor to an old function's unchanged behaviour unless a new test reaches it."""

from __future__ import annotations

import re
import unittest
from collections.abc import Mapping

from project_validator.ecosystems.javascript.analysis import _LAB_DEFAULT_FILES, _eslint, _eslint_security
from project_validator.ecosystems.ruby.practices import _without
from project_validator.ecosystems.swift import _swiftlint
from project_validator.facts import Command, Facts, Origin, Setting
from project_validator.facts.analysis import lints
from project_validator.facts.tools import CORRECTS
from tests.support import make_context, temp_project


def _command(line: str, directory: str | None = None) -> Command:
    return Command(origin=Origin(path="ci.yml"), job="lint", argv=tuple(line.split()), line=line, directory=directory)


def _facts(files: Mapping[str, str]) -> Facts:
    with temp_project({"package.json": '{"name": "a"}\n', **files}) as root:
        return make_context(root).facts


class LintsTests(unittest.TestCase):
    def test_a_run_given_a_fixing_option_is_weaker_unless_its_fixes_are_kept(self) -> None:
        claim = lints(lambda command: command.argv[0] == "lint", ("--fix", "--write"))
        facts = Facts(())
        self.assertIsNone(claim(_command("other --fix"), facts))
        for line, advisory in (("lint .", ""), ("lint --fix .", CORRECTS), ("lint --write .", CORRECTS)):
            with self.subTest(line=line):
                run = claim(_command(line), facts)
                self.assertIsNotNone(run)
                self.assertEqual(run.advisory if run else None, advisory)

    def test_without_fixing_options_no_run_is_weaker(self) -> None:
        run = lints(lambda _command: True)(_command("lint --fix ."), Facts(()))
        self.assertEqual(run.advisory if run else None, "")


class WithoutTests(unittest.TestCase):
    def test_a_line_giving_one_of_the_options_is_refused(self) -> None:
        pattern = re.compile(rf"^rubocop{_without(frozenset({'-a', '--fix-layout'}))}")
        for line, matches in (
            ("rubocop -a", False),
            ("rubocop --fix-layout x", False),
            ("rubocop", True),
            ("rubocop -ab", True),
            ("rubocop --fix-layout-x", True),
            ("rubocop x-a", True),
        ):
            with self.subTest(line=line):
                self.assertEqual(bool(pattern.match(line)), matches)


class EslintTests(unittest.TestCase):
    def test_eslint_and_next_lint_run_it_weaker_when_fixing(self) -> None:
        facts = _facts({})
        for line, advisory in (("eslint .", ""), ("next lint", ""), ("eslint --fix .", CORRECTS)):
            with self.subTest(line=line):
                run = _eslint(_command(line), facts)
                self.assertEqual(run.advisory if run else None, advisory)
        self.assertIsNone(_eslint(_command("next build"), facts))

    def test_lab_lints_its_default_files_unless_a_flat_config_or_typescript_says_otherwise(self) -> None:
        bare = _facts({})
        self.assertIsNone(_eslint(_command("lab"), bare))
        for line in ("lab -L", "lab --lint"):
            with self.subTest(line=line):
                run = _eslint(_command(line), bare)
                self.assertEqual(run.paths if run else None, _LAB_DEFAULT_FILES)
        run = _eslint(_command("lab -L --typescript"), bare)
        self.assertEqual(run.paths if run else None, ())
        flat = _facts({"pkg/eslint.config.js": "export default [];\n"})
        for directory, paths in (("pkg", ()), (None, _LAB_DEFAULT_FILES)):
            with self.subTest(directory=directory):
                run = _eslint(_command("lab -L", directory), flat)
                self.assertEqual(run.paths if run else None, paths)


class EslintSecurityTests(unittest.TestCase):
    """CI re-tests the module's claims this file reaches: eslint-plugin-security's too."""

    def test_eslint_or_next_lint_scans_with_the_security_plugin_on(self) -> None:
        plugin = Setting(origin=Origin(path="eslint.config.js"), tool="eslint", key="security plugin", value=True)
        for line in ("eslint .", "next lint"):
            with self.subTest(line=line):
                found = _eslint_security(_command(line), Facts((plugin,)))
                self.assertEqual(found.read if found else None, ("eslint.config.js",))
        self.assertIsNone(_eslint_security(_command("next build"), Facts((plugin,))))
        for other in (
            Setting(origin=Origin(path="x"), tool="other", key="security plugin", value=True),
            Setting(origin=Origin(path="x"), tool="eslint", key="other", value=True),
        ):
            with self.subTest(other=other):
                self.assertIsNone(_eslint_security(_command("eslint ."), Facts((other,))))


class SwiftlintTests(unittest.TestCase):
    def test_a_build_runs_it_only_through_swiftpm_s_swiftlint_plugin(self) -> None:
        plugin = Setting(origin=Origin(path="Package.swift"), tool="SwiftPM", key="plugin", value="SwiftLint")
        found = _swiftlint(_command("swift build"), Facts((plugin,)))
        self.assertEqual(found.read if found else None, ("Package.swift",))
        for other in (
            Setting(origin=Origin(path="Package.swift"), tool="other", key="plugin", value="SwiftLint"),
            Setting(origin=Origin(path="Package.swift"), tool="SwiftPM", key="other", value="SwiftLint"),
            Setting(origin=Origin(path="Package.swift"), tool="SwiftPM", key="plugin", value="Other"),
        ):
            with self.subTest(other=other):
                self.assertIsNone(_swiftlint(_command("swift build"), Facts((other,))))


if __name__ == "__main__":
    unittest.main()
