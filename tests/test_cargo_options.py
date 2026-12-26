"""cargo's toolchain and global options before its subcommand hide nothing it runs (#901)."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import ClassVar

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.sanitizers import sanitizers
from project_validator.checks.tests_run import tests_run
from project_validator.core import Status
from project_validator.ecosystems.rust import RUST, cargo_build_types, cargo_profile_build_types, cargo_subcommand
from project_validator.facts import Command, Origin
from project_validator.facts.tools import InertRun, ToolRun
from tests.support import github_job, make_context, project_facts, run_as, temp_project

CRATE = {"Cargo.toml": "[package]\nname = 'a'\nversion = '0.1.0'\n", "src/lib.rs": ""}
GLOBALS = ("+nightly", "--locked", "--config ci.toml", "-Zunstable-options", "-q", "--color always")


def _command(line: str) -> Command:
    return Command(origin=Origin(path="ci.yml"), job="build", argv=tuple(line.split()), line=line, directory=".")


def _tools(line: str) -> set[str]:
    facts = project_facts({**CRATE, **github_job("ubuntu-latest", line)})
    return {run.tool for run in facts.of(ToolRun)}


class CargoOptionsTests(unittest.TestCase):
    def test_a_subcommand_is_found_after_the_global_options(self) -> None:
        found = [cargo_subcommand(_command(f"cargo {option} fuzz run t"), "fuzz") for option in GLOBALS]
        self.assertEqual(found, [("fuzz", "run", "t")] * len(GLOBALS))
        others = [cargo_subcommand(_command(line), "fuzz") for line in ("cargo build", "cargo-fuzz run t", "cargo")]
        self.assertEqual(others, [None] * 3)

    def test_test_coverage_format_fuzz_and_audit_runs_are_found(self) -> None:
        lines = {
            "cargo --locked test": "cargo test",
            "cargo --config ci.toml llvm-cov --lcov": "cargo-llvm-cov",
            "cargo +nightly --locked fuzz run target": "cargo-fuzz",
            "cargo -q fmt --check": "rustfmt",
            "cargo --frozen deny check": "cargo deny",
            "cargo --locked tarpaulin --out Lcov": "cargo test",
            "cargo +nightly --locked nextest run": "cargo test",
        }
        self.assertEqual([tool in _tools(line) for line, tool in lines.items()], [True] * len(lines))

    def test_the_build_type_is_read_after_the_global_options(self) -> None:
        lines = (
            "cargo --locked build --release",
            "cargo -q test",
            "cargo --locked build --profile release",
            "cargo --locked build --profile fast",
            "cargo --locked fmt",
        )
        found = [cargo_build_types(_command(line)) for line in lines]
        expected = [frozenset({"release"}), frozenset({"debug"}), frozenset({"release"}), frozenset(), frozenset()]
        self.assertEqual(found, expected)

    def test_only_test_runs_are_cargo_test_s(self) -> None:
        lines = {
            "cargo --locked llvm-cov --lcov": True,
            "wasm-pack test --node": True,
            "cargo --locked build": False,
            "cargo --locked fmt": False,
        }
        self.assertEqual({line: "cargo test" in _tools(line) for line in lines}, lines)

    def test_a_custom_profile_is_read_after_the_global_options(self) -> None:
        manifest = '[profile.fast]\ninherits = "release"\n'
        read = {"app/Cargo.toml": manifest}.get
        lines = ("cargo --locked build --profile fast", "cargo -q test", "cargo --locked fmt --profile fast")
        found = [cargo_profile_build_types(replace(_command(line), directory="app"), read) for line in lines]
        found.append(cargo_profile_build_types(_command("cargo build --profile fast"), read))
        self.assertEqual(found, [frozenset({"release"}), frozenset(), frozenset(), frozenset()])

    def test_a_profile_s_build_type_is_its_built_in_ancestor_s(self) -> None:
        manifests = (
            '[profile.fast]\ninherits = "mid"\n[profile.mid]\ninherits = "release"\n',
            '[profile.fast]\ninherits = "dev"\n',
            '[profile.fast]\ninherits = "gone"\n',
            "[profile.fast]\nopt-level = 3\n",
            "[profile]\nfast = 1\n",
            '[profile.fast]\ninherits = "slow"\n[profile.slow]\ninherits = "fast"\n',
            "[profile.fast]\ninherits = 1\n",
        )
        command = _command("cargo --locked build --profile fast")
        found = [cargo_profile_build_types(command, {"Cargo.toml": text}.get) for text in manifests]
        self.assertEqual(found, [frozenset({"release"}), frozenset({"debug"})] + [frozenset()] * 5)

    def test_cargo_fmt_rewriting_after_the_global_options_enforces_nothing(self) -> None:
        """Unless the job then fails on what it changed."""
        steps = (
            ("cargo --locked fmt",),
            ("cargo +nightly -q fmt --all", "git diff --exit-code"),
            ("cargo --locked fmt --all -- --check",),
        )
        found = [run_as(self, code_formatting, {**CRATE, **github_job("ubuntu-latest", *run)}, RUST) for run in steps]
        self.assertEqual([result.status for result in found], [Status.FAIL, Status.PASS, Status.PASS])

    def test_miri_is_found_after_the_global_options(self) -> None:
        lines = ("cargo +nightly --locked miri test", "cargo --config ci.toml miri nextest run")
        found = [run_as(self, sanitizers, {**CRATE, **github_job("ubuntu-latest", line)}, RUST) for line in lines]
        self.assertEqual([result.message for result in found], ["sanitizers run in CI: cargo miri test"] * 2)


class CargoDenyTests(unittest.TestCase):
    """cargo-deny audits when its `check` covers advisories, after cargo's global options or run directly (#901)."""

    def test_only_a_check_covering_advisories_audits(self) -> None:
        lines = {
            "cargo --locked deny check": True,
            "cargo-deny check": True,
            "cargo deny check advisories bans": True,
            "cargo deny check bans": False,
            "cargo deny fetch": False,
            "cargo hack check": False,
        }
        self.assertEqual({line: "cargo deny" in _tools(line) for line in lines}, lines)


class CargoPackageSelectionTests(unittest.TestCase):
    """`-p` selects the packages a cargo test run tests; one naming none of ours tests none of them (#902)."""

    WORKSPACE: ClassVar[dict[str, str]] = {
        "Cargo.toml": '[workspace]\nmembers = ["one", "two"]\n',
        "one/Cargo.toml": '[package]\nname = "one-crate"\n',
        "two/Cargo.toml": '[package]\nname = "two-crate"\n',
        "one/src/lib.rs": "",
        "two/src/lib.rs": "",
        "one/tests/t.rs": "#[test]\nfn t() {\n    assert_eq!(1 + 1, 2);\n}\n",
        "two/tests/t.rs": "#[test]\nfn t() {\n    assert_eq!(1 + 1, 2);\n}\n",
    }

    def _units(self, line: str) -> dict[str, Status]:
        with temp_project({**self.WORKSPACE, **github_job("ubuntu-latest", line)}) as root:
            result = tests_run.run(make_context(root))
        return {place.unit: place.result.status for place in result.places}

    def test_a_test_run_reaches_the_packages_it_selects(self) -> None:
        lines = ("cargo test", "cargo test -p one-crate", "cargo test --package 'o*'", "cargo test -p serde")
        found = [self._units(line) for line in lines]
        expected = [
            {"one": Status.PASS, "two": Status.PASS},
            {"one": Status.PASS, "two": Status.FAIL},
            {"one": Status.PASS, "two": Status.FAIL},
            {"one": Status.FAIL, "two": Status.FAIL},
        ]
        self.assertEqual(found, expected)

    def test_a_run_of_other_packages_says_which_it_selects(self) -> None:
        facts = project_facts({**self.WORKSPACE, **github_job("ubuntu-latest", "cargo test -p serde -p rand")})
        reasons = [run.reason for run in facts.of(InertRun) if run.tool == "cargo test"]
        self.assertEqual(reasons, ["-p serde, rand selects no package of this project"])
