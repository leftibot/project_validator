"""How a tool claims the commands that run it: by its program and subcommands, by its options, and by combinations."""

from __future__ import annotations

import unittest
from typing import Any

from project_validator.facts import NOTHING, Facts
from project_validator.facts.arguments import after_separator, program, program_names, starts_with, takes_value
from project_validator.facts.audit import auditor
from project_validator.facts.links import link_checker
from project_validator.facts.migrations import MIGRATION_DEFINITION, migration_linter
from project_validator.facts.schema import compatibility_checker, example_checker, validator
from project_validator.facts.security import scanner
from project_validator.facts.testing import test_runner, tested
from project_validator.facts.tools import (
    RUNS,
    Definition,
    Run,
    Tool,
    all_of,
    any_of,
    aspect_tool,
    provided,
    starts,
    when,
    with_option,
)
from tests.support import command


class StartsWithTests(unittest.TestCase):
    def test_a_command_s_program_and_prefix_are_worked_out_once(self) -> None:
        """#977: every tool asks of every command."""
        starts_with.cache_clear()  # earlier tests fill it
        self.assertIs(program(("./bin/tool.exe",)), program(("./bin/tool.exe",)))
        # What a command runs: its last path part, without a Windows suffix; nothing for no words.
        for argv, name in ((("a/b/c",), "c"), (("C:\\x\\run.cmd",), "run"), (("make.bat",), "make"), ((), "")):
            with self.subTest(argv=argv):
                self.assertEqual(program(argv), name)
        for _ in range(2):
            starts_with(("cargo", "test"), ("cargo", "test"))
        self.assertEqual(starts_with.cache_info().hits, 1)

    def test_the_program_is_matched_by_name(self) -> None:
        self.assertEqual(starts_with(("./vendor/bin/phpunit", "--coverage"), ("phpunit",)), ("phpunit",))
        self.assertEqual(
            starts_with(("C:\\tools\\cmake.exe", "--build", "b"), ("cmake", "--build")), ("cmake", "--build")
        )

    def test_a_scoped_npm_package_is_one_name(self) -> None:
        # `npx @redocly/cli lint` runs the package, not a program `cli` in a directory `@redocly`.
        self.assertEqual(starts_with(("@redocly/cli", "lint"), ("@redocly/cli", "lint")), ("@redocly/cli", "lint"))
        self.assertEqual(starts_with(("@redocly/cli", "lint"), ("cli", "lint")), ("cli", "lint"))
        # Its own name still counts.
        self.assertEqual(starts_with(("@biomejs/biome", "ci"), ("biome", "ci")), ("biome", "ci"))
        self.assertEqual(starts_with(("@scope/bin/tool",), ("tool",)), ("tool",))

    def test_the_first_matching_prefix_is_returned(self) -> None:
        self.assertEqual(
            starts_with(("cargo", "test", "--all"), ("cargo", "fmt"), ("cargo", "test")), ("cargo", "test")
        )

    def test_subcommands_must_follow_the_program(self) -> None:
        self.assertIsNone(starts_with(("go", "-C", "x", "test"), ("go", "test")))
        self.assertIsNone(starts_with(("go",), ("go", "test")))
        self.assertIsNone(starts_with((), ("go",)))


class ArgumentTests(unittest.TestCase):
    def test_a_program_goes_by_its_name_and_a_scoped_package_by_its_short_name_too(self) -> None:
        self.assertEqual(program_names(("/usr/bin/gcc", "-c")), ("gcc",))
        self.assertEqual(program_names(("@biomejs/biome", "check")), ("@biomejs/biome", "biome"))

    def test_the_words_after_the_separator(self) -> None:
        """#857: a wrapped command's words, or none without `--`."""
        self.assertEqual(after_separator(("nix", "run", ".#a", "--", "-v", "x")), ("-v", "x"))
        self.assertEqual(after_separator(("a", "--")), ())
        self.assertEqual(after_separator(("a", "b")), ())

    def test_whether_an_option_takes_the_next_word(self) -> None:
        """#857: a listed program's valued options and their prefixes where it allows them; any option of another."""
        for argv, before, takes in (
            (("shellcheck", "-x", "a.sh"), "-x", False),
            (("shellcheck", "-e", "SC1", "a.sh"), "-e", True),
            (("mypy", "--config", "m.ini"), "--config", True),
            (("pytest", "--cov-con", "x"), "--cov-con", False),
            (("tool", "-x", "a"), "-x", True),
            (("tool", "--a=1", "b"), "--a=1", False),
            (("tool", "a", "b"), "a", False),
            # #757: one dash or two alike, for the parsers that read them so (LLVM's cl, Go's flag).
            (("clang-format", "-style", "file", "a.cpp"), "-style", True),
            (("gofmt", "-r", "a -> b", "x.go"), "-r", True),
            (("clang-format", "-i", "a.cpp"), "-i", False),
            # #757: the subcommand after the program's own options (`+toolchain`, flags).
            (("cargo", "+nightly", "clippy", "--all-targets", "x"), "--all-targets", False),
            (("cargo", "--locked", "test", "--release", "x"), "--release", False),
            (("cargo", "test", "--release", "x"), "--release", False),
            # #757: a scoped npm package is listed by its short name too.
            (("@biomejs/biome", "check", "--write", "src"), "--write", False),
            # #757: options of the plugins flake8 always has (mccabe, pyflakes), and of ESLint's eslintrc mode.
            (("flake8", "--max-complexity", "10"), "--max-complexity", True),
            (("flake8", "--builtins", "_"), "--builtins", True),
            (("eslint", "--env", "browser"), "--env", True),
            (("eslint", "--rulesdir", "rules"), "--rulesdir", True),
            (("eslint", "--resolve-plugins-relative-to", "."), "--resolve-plugins-relative-to", True),
        ):
            with self.subTest(argv=argv):
                self.assertIs(takes_value(argv, before), takes)


class AspectToolTests(unittest.TestCase):
    def test_a_run_provides_its_levels_and_is_heuristic_only_when_told_or_a_setting_is(self) -> None:
        self.assertEqual(
            provided("audit", RUNS, None), Run(provides={"audit": frozenset({RUNS})}, read=(), heuristic=False)
        )
        self.assertTrue(provided("audit", heuristic=True).heuristic)

    def test_a_tool_of_one_level_of_one_aspect(self) -> None:
        """#862: the factories of audit, schema, links and the rest build their tools here."""
        claims = when(starts(("t",)), lambda: provided("audit", RUNS))
        tool = aspect_tool("audit", RUNS, name="t", languages=frozenset("C"), how="run t", claims=claims, reads=("u",))
        self.assertEqual((tool.name, tool.languages, tool.claims, tool.reads), ("t", frozenset("C"), claims, ("u",)))
        self.assertEqual((tool.can, dict(tool.definitions)), ({"audit": {RUNS: "run t"}}, {}))
        definition = Definition(found=lambda _facts: iter(()), default=False, describe="d")
        defined = aspect_tool("a", RUNS, name="t", languages=frozenset(), how="", claims=claims, definition=definition)
        self.assertEqual(dict(defined.definitions), {"a": definition})

    def test_each_factory_gives_the_tool_of_its_aspect_and_level(self) -> None:
        """Each keeps its name and claim keyword and builds the tool `aspect_tool` does (#862)."""
        claims = when(starts(("t",)), lambda: provided("audit", RUNS))
        common: dict[str, Any] = {"name": "t", "languages": frozenset({"X"}), "how": "run t", "reads": ("other",)}
        tests = Definition(found=lambda _facts: ["a_test.x"])
        for tool, aspect, level, definitions in (
            (auditor(**common, audits=claims), "audit", "runs", NOTHING),
            (link_checker(**common, checks=claims), "links", "checked", NOTHING),
            (validator(**common, validates=claims), "schema", "validates", NOTHING),
            (example_checker(**common, checks=claims), "examples", "checked", NOTHING),
            (compatibility_checker(**common, checks=claims), "compatibility", "breaking", NOTHING),
            (scanner(**common, scans=claims), "security", "scans", NOTHING),
            (migration_linter(**common, checks=claims), "migrations", "linted", {"migrations": MIGRATION_DEFINITION}),
            (test_runner(**common, runs=claims, tests=tests), "test", "runs", {"test": tests}),
        ):
            with self.subTest(aspect=aspect):
                expected = Tool(
                    name="t",
                    languages=frozenset({"X"}),
                    can={aspect: {level: "run t"}},
                    claims=claims,
                    reads=("other",),
                    definitions=definitions,
                )
                self.assertEqual(tool, expected)


class ClaimTests(unittest.TestCase):
    def test_starts_reads_the_command_as_run(self) -> None:
        runs = starts(("go", "test"), ("gotestsum",))
        self.assertTrue(runs(command("go test ./...")))
        self.assertTrue(runs(command("$GO test", env={"GO": "go"})))
        self.assertFalse(runs(command("go build ./...")))

    def test_with_option_accepts_the_option_alone_or_with_a_value(self) -> None:
        asked = with_option("--coverage", "-c")
        self.assertTrue(asked(command("bun test --coverage")))
        self.assertTrue(asked(command("bun test --coverage=lcov")))
        self.assertTrue(asked(command("bun test -c")))
        self.assertFalse(asked(command("bun test")))

    def test_all_of_and_any_of_combine_conditions(self) -> None:
        covered = all_of(starts(("swift", "test")), with_option("--enable-code-coverage"))
        self.assertTrue(covered(command("swift test --enable-code-coverage")))
        self.assertFalse(covered(command("swift test")))
        self.assertFalse(covered(command("swift build --enable-code-coverage")))
        tests = any_of(starts(("swift", "test")), all_of(starts(("xcodebuild",)), with_option("test")))
        self.assertTrue(tests(command("swift test")))
        self.assertTrue(tests(command("xcodebuild test -scheme App")))
        self.assertFalse(tests(command("xcodebuild build")))

    def test_when_makes_a_claim_of_a_condition(self) -> None:
        claim = when(all_of(starts(("go", "test")), with_option("-cover")), tested)
        self.assertIsNotNone(claim(command("go test -cover ./..."), Facts()))
        self.assertIsNone(claim(command("go test ./..."), Facts()))
