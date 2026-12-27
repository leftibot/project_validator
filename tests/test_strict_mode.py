"""Judging strict mode (`policy.strict_mode`): a script that goes on after a failing command fails; one lacking only
the rest (`-u`, pipefail; PowerShell's `Set-StrictMode`) warns (the core rule, docs/rules.md section 2)."""

from __future__ import annotations

import unittest

from project_validator import policy_tables
from project_validator.core import Result, Status
from project_validator.ecosystems import BUILT_IN
from project_validator.ecosystems.docker import DOCKERFILE
from project_validator.ecosystems.model import languages_of
from project_validator.ecosystems.shell import POWERSHELL, SHELL
from project_validator.policy.strict_mode import judge_strict_mode
from project_validator.questions.strict_mode import StrictModeAnswer, strict_mode_answers
from tests.support import make_context, temp_project

_SHELL_HINT = "start each script with set -euo pipefail"


def _judged(language: str, *scripts: tuple[str, str], rest_only: frozenset[str] = frozenset()) -> Result:
    answer = StrictModeAnswer(language=language, unit=".", scripts=scripts, rest_only=rest_only)
    return judge_strict_mode(answer, allow_unknown=False)


class JudgeStrictModeTests(unittest.TestCase):
    def test_the_wording_table_names_only_languages_there_are(self) -> None:
        """A misspelt language in policy/strict_mode.toml would leave that language with the shells' wording."""
        known = languages_of(BUILT_IN)
        for table in ("hints", "files"):
            with self.subTest(table=table):
                self.assertLessEqual(set(policy_tables.load("strict_mode")[table]) - {"default"}, known)

    def test_every_script_strict_passes(self) -> None:
        self.assertEqual(
            _judged(SHELL, ("a.sh", ""), ("b.sh", "")), Result.passed("strict mode is on in all 2 scripts")
        )

    def test_dockerfiles_are_named_as_such(self) -> None:
        self.assertEqual(
            _judged(DOCKERFILE, ("Dockerfile", ""), ("web/Dockerfile", "")),
            Result.passed("strict mode is on in all 2 Dockerfiles"),
        )

    def test_the_share_without_it_fails_and_is_kept(self) -> None:
        result = _judged(SHELL, ("a.sh", "-e"), ("b.sh", ""))
        self.assertEqual(
            (result.status, result.message, result.details, result.histogram),
            (
                Status.FAIL,
                "strict mode is off in 1 of 2 scripts",
                ("a.sh: lacks -e", _SHELL_HINT),
                ((("absent",), 0.5), ((), 0.5)),
            ),
        )
        self.assertEqual(_judged(SHELL, ("a.sh", "-e")).message, "strict mode is off in 1 script")
        self.assertEqual(
            _judged(POWERSHELL, ("a.ps1", "Set-StrictMode -Version Latest")).details[-1],
            "start each script with Set-StrictMode and $ErrorActionPreference = 'Stop'",
        )

    def test_twenty_are_named_and_the_rest_counted(self) -> None:
        def scripts(count: int) -> tuple[tuple[str, str], ...]:
            return tuple((f"{index:02}.sh", "-e") for index in range(count))

        self.assertEqual(len(_judged(SHELL, *scripts(20)).details), 21)
        self.assertEqual(_judged(SHELL, *scripts(21)).details[20:], ("and 1 more", _SHELL_HINT))
        self.assertEqual(_judged(SHELL, *scripts(22)).details[20:], ("and 2 more", _SHELL_HINT))

    def test_a_script_lacking_only_the_rest_warns(self) -> None:
        self.assertEqual(
            _judged(SHELL, ("a.sh", "-u -o pipefail"), ("b.sh", ""), rest_only=frozenset({"a.sh"})),
            Result.warned(
                "all 2 scripts stop on the first failure, but 1 lacks the rest of strict mode",
                "a.sh: lacks -u -o pipefail",
                _SHELL_HINT,
                cause="core-only",
            ),
        )
        mixed = _judged(SHELL, ("a.sh", "-e"), ("b.sh", "-o pipefail"), ("c.sh", ""), rest_only=frozenset({"b.sh"}))
        # Each script keeps its own cause (#939): b.sh stops but lacks the rest, so it is core-only, not whole.
        self.assertEqual(
            (mixed.status, mixed.message, mixed.details, mixed.histogram),
            (
                Status.FAIL,
                "strict mode is off in 1 of 3 scripts",
                ("a.sh: lacks -e", "b.sh: lacks -o pipefail", _SHELL_HINT),
                ((("absent",), 1 / 3), (("core-only",), 1 / 3), ((), 1 / 3)),
            ),
        )

    def test_each_script_is_one_item_of_its_own_cause(self) -> None:
        """Whatever its size (#933, #939): a core-only script beside a strict one fills half its lines as core-only."""
        warned = _judged(SHELL, ("a.sh", "-u"), ("b.sh", ""), rest_only=frozenset({"a.sh"}))
        self.assertEqual(warned.histogram, ((("core-only",), 0.5), ((), 0.5)))

    def test_the_warning_counts_one_script_and_several(self) -> None:
        rest = frozenset({"a.sh", "b.sh"})
        self.assertEqual(
            _judged(SHELL, ("a.sh", "-u"), rest_only=rest).message,
            "1 script stops on the first failure, but lacks the rest of strict mode",
        )
        self.assertEqual(
            _judged(SHELL, ("a.sh", "-u"), ("b.sh", "-u"), ("c.sh", ""), rest_only=rest).message,
            "all 3 scripts stop on the first failure, but 2 lack the rest of strict mode",
        )

    def test_the_answer_lists_its_scripts(self) -> None:
        answer = StrictModeAnswer(language=DOCKERFILE, unit=".", scripts=(("Dockerfile", "set -e"),))
        self.assertEqual(answer.as_dict(), {"language": DOCKERFILE, "unit": ".", "scripts": [["Dockerfile", "set -e"]]})
        listed = StrictModeAnswer(language=DOCKERFILE, unit="a", scripts=(), rest_only=frozenset({"b", "a"}))
        self.assertEqual(
            listed.as_dict(), {"language": DOCKERFILE, "unit": "a", "scripts": [], "rest_only": ["a", "b"]}
        )


_CRATE = "[package]\nname = 'x'\nversion = '0.1.0'\n"
_UNITS = {
    "a/Cargo.toml": _CRATE,
    "a/src/lib.rs": "".join(f"pub fn f{n}() {{}}\n" for n in range(6)),
    "a/build.sh": "#!/bin/sh\nset -eu\n",
    "b/Cargo.toml": _CRATE,
    "b/src/lib.rs": "".join(f"pub fn f{n}() {{}}\n" for n in range(6)),
    "b/run.sh": "#!/bin/sh\n",
}


class StrictModeAnswersTests(unittest.TestCase):
    def test_each_unit_s_scripts_are_its_own(self) -> None:
        with temp_project(_UNITS) as root:
            answers = strict_mode_answers(SHELL, make_context(root).facts)
            auxiliary = strict_mode_answers(SHELL, make_context(root, auxiliary=("shell",)).facts)
            # Shell is product code in b/, so every unit is judged at full strength.
            partly = strict_mode_answers(SHELL, make_context(root, auxiliary=("a/",)).facts)
        units = [
            {"language": SHELL, "unit": "a", "scripts": [["a/build.sh", ""]]},
            {"language": SHELL, "unit": "b", "scripts": [["b/run.sh", "-e -u"]]},
        ]
        self.assertEqual(answers.as_dict(), {"language": SHELL, "units": units, "auxiliary": {}})
        self.assertEqual(auxiliary.auxiliary, {"a": ("shell",), "b": ("shell",)})
        self.assertEqual((auxiliary.language, auxiliary.as_dict()["units"]), (SHELL, units))
        self.assertEqual(partly.auxiliary, {})
