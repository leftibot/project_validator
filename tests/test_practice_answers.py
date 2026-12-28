"""A practice's answers for a language: one for each unit with the language's own code, else one for the project."""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any
from unittest import mock

from project_validator.core import Result, Status
from project_validator.facts import Facts
from project_validator.facts.analysis import ANALYSIS
from project_validator.facts.practices import Evidence, Practice, PracticeName, Requirement, Wording, always, required
from project_validator.policy.practices import judge_any_one
from project_validator.questions import Answer
from project_validator.questions import practices as asked
from project_validator.questions.practices import Compiled, PracticeAnswer, _lacking, practice_answer, practice_answers
from project_validator.text import pattern
from tests.support import make_context, project_facts, temp_project

MAIN = "int main() { return 0; }\n"
CMAKE = "cmake_minimum_required(VERSION 3.21)\nproject({name} CXX)\nadd_executable({name} main.cpp)\n"
STRICT = "add_compile_options(-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Werror)\n"
PYTHON = {"pyproject.toml": "[project]\nname = 'app'\nversion = '1'\n", "app.py": "x = 1\n"}
# Two units with C++; the root has none of its own.
TWO_UNITS = {
    "app/CMakeLists.txt": CMAKE.format(name="app"),
    "app/main.cpp": MAIN,
    "lib/CMakeLists.txt": CMAKE.format(name="lib") + STRICT,
    "lib/main.cpp": MAIN,
}


def _facts(files: Mapping[str, str]) -> Facts:
    with temp_project(files) as root:
        return make_context(root).facts


class PracticeAnswersTests(unittest.TestCase):
    def test_each_lacking_requirement_adds_its_places_lowering_and_idle_tools(self) -> None:
        """#965: a requirement after one that lowers keeps it lowered, and each one's idle tools are kept."""
        lowered = Requirement(name="a", lacking=lambda _: ("x.toml",), lowers=True, tools=("ruff check",))
        missing = Requirement(name="b", lacking=lambda _: ("y.toml",), tools=("mypy",))
        practice = replace(PRACTICE, requirements=always(lowered, missing))
        facts = project_facts({"app.py": "", "ruff.toml": "line-length = 100\n", **MYPY_SETTINGS})
        compiled = Compiled(compiler=None, found=(), missing=("a", "b"))
        self.assertEqual(
            _lacking(practice, facts, (compiled,)),
            (
                (("a", ("x.toml",)), ("b", ("y.toml",))),
                ("a",),
                (("ruff check", ("ruff.toml",)), ("mypy", ("mypy.ini",))),
            ),
        )

    def test_each_unit_with_the_language_s_code_has_its_answer(self) -> None:
        facts = _facts(TWO_UNITS)
        for name in (PracticeName.WARNINGS, PracticeName.WARNINGS_AS_ERRORS):
            with self.subTest(name=name):
                found = practice_answers(name)("C++", facts)
                self.assertEqual(found.language, "C++")
                self.assertEqual([answer.unit for answer in found.units], ["app", "lib"])
                expected = tuple(practice_answer(name, "C++", facts, unit) for unit in ("app", "lib"))
                self.assertEqual(found.units, expected)
                self.assertEqual(dict(found.auxiliary), {})
                # The project as a whole is another answer: the units are asked one by one.
                whole = practice_answer(name, "C++", facts)
                self.assertIsNotNone(whole)
                self.assertNotIn(whole, found.units)

    def test_a_language_only_in_auxiliary_code_has_one_answer_for_the_project(self) -> None:
        facts = _facts({**PYTHON, "tests/data/demo.cpp": MAIN})
        found = practice_answers(PracticeName.WARNINGS)("C++", facts)
        self.assertEqual(found.language, "C++")
        self.assertEqual(found.units, (practice_answer(PracticeName.WARNINGS, "C++", facts),))
        self.assertEqual([answer.unit for answer in found.units], ["."])
        self.assertEqual(dict(found.auxiliary), {".": ("only in test code",)})

    def test_a_language_the_practice_asks_nothing_of_has_no_answer(self) -> None:
        facts = _facts(TWO_UNITS)
        found = practice_answers(PracticeName.WARNINGS)("CMake", facts)
        self.assertEqual((found.language, found.units, dict(found.auxiliary)), ("CMake", (), {}))


# A practice made here: two settings a lint run is given; mypy's runs meet the second too.
STRICTLY = required(pattern("--strict", r"--strict\b"), in_files=False)
PEDANTIC = required(pattern("--pedantic", r"--pedantic\b"), in_files=False, tools=("mypy",))
PRACTICE = Practice(
    name="strictness",
    languages=frozenset({"Python", "Shell"}),
    requirements=always(STRICTLY, PEDANTIC),
    words=Wording(kind="strict settings"),
)
CI = "CI (.github/workflows/ci.yml)"
ONE_FOUND = Compiled(compiler=None, found=(("--strict", (CI,)),), missing=("--pedantic",))
BOTH_FOUND = Compiled(compiler=None, found=(("--strict", (CI,)), ("--pedantic", (CI,))), missing=())
MYPY_SETTINGS = {"mypy.ini": "[mypy]\nstrict = True\n"}
TWO_PYTHON_UNITS = {
    "app/pyproject.toml": PYTHON["pyproject.toml"],
    "app/app.py": "x = 1\n",
    "lib/pyproject.toml": "[project]\nname = 'lib'\nversion = '1'\n",
    "lib/lib.py": "y = 2\n",
}


def _ask(
    practice: Practice,
    files: Mapping[str, str],
    *steps: str | Mapping[str, object],
    unit: str | None = None,
    language: str = "Python",
) -> PracticeAnswer | None:
    """The answer for `practice` in a project whose one CI job runs `steps`."""
    parsed = [{"run": step} if isinstance(step, str) else step for step in steps]
    workflow = {"on": "push", "jobs": {"build": {"runs-on": "ubuntu-latest", "steps": parsed}}}
    with temp_project({**files, ".github/workflows/ci.yml": json.dumps(workflow)}) as root:
        facts = make_context(root).facts
        with mock.patch.object(asked, "practices_of", return_value=(practice,)):
            return practice_answer(practice.name, language, facts, unit)


def _answer(practice: Practice = PRACTICE, **fields: object) -> PracticeAnswer:
    """The answer for Python in the whole project that `fields` say, of `practice`."""
    given: dict[str, Any] = {"language": "Python", "unit": ".", "answer": Answer.NO, "compiled": (), **fields}
    return PracticeAnswer(practice=practice, **given)


def _gcc_build(_facts: Facts, compiler: str | None) -> tuple[Evidence, ...]:
    return (Evidence("the gcc build"),) if compiler == "gcc" else ()


def _gcc_build_of_python(_facts: Facts, compiler: str | None) -> tuple[Evidence, ...]:
    return (Evidence("the gcc build", languages=frozenset({"Python"})),) if compiler == "gcc" else ()


def _gcc_build_behind_an_option(facts: Facts, compiler: str | None) -> tuple[Evidence, ...]:
    found = bool(facts.all) and compiler == "gcc"
    return (Evidence("the gcc build", requires=frozenset({"GUARDED"})),) if found else ()


def _behind(*switches: str) -> Callable[[Facts, str | None], tuple[Evidence, ...]]:
    """What finds a requirement twice in the build, and once in a preset, each time behind `switches`."""
    requires = frozenset(switches)
    return lambda _facts, _compiler: (
        Evidence("the build", requires=requires),
        Evidence("the build", requires=requires),
        Evidence("a preset", requires=requires),
    )


def _of_gcc(requirement: Requirement) -> Practice:
    """PRACTICE asking only `requirement`, and only of gcc, its one compiler."""
    return replace(
        PRACTICE,
        compilers=lambda _facts: ("gcc",),
        requirements=lambda _facts, compiler: (requirement,) if compiler == "gcc" else (),
    )


def _saying(said: tuple[str | None, ...]) -> Callable[[Facts, str | None], tuple[Evidence, ...]]:
    """What finds a requirement in one file for each of `said`, which is what that file shows of it."""
    return lambda _facts, _compiler: tuple(Evidence(f"file {number}", shown=shown) for number, shown in enumerate(said))


class HandMadePracticeTests(unittest.TestCase):
    """A practice's answer, asked of practices made here."""

    def test_one_ci_meets(self) -> None:
        found = _ask(PRACTICE, PYTHON, "lint --strict --pedantic .")
        self.assertEqual(found, _answer(answer=Answer.YES, compiled=(BOTH_FOUND,)))

    def test_an_any_one_practice_says_what_it_misses(self) -> None:
        """judge_any_one's own sentences, for a practice that words none of them (upstream #772 changed it)."""
        unread = _answer(answer=Answer.UNKNOWN, unknowns=("the mypy settings: no",), compiled=(ONE_FOUND,))
        self.assertEqual(
            judge_any_one(unread, allow_unknown=False),
            Result(
                status=Status.UNKNOWN,
                message="whether warnings are treated as errors is unknown: some of what it runs could not be read",
                details=(
                    "not read: the mypy settings: no",
                    "enable --pedantic",
                    "pass --allow-unknown to judge only what could be read",
                ),
            ),
        )
        partly = _answer(compiled=(ONE_FOUND,), parts_found=("a", "b"), parts_missing=("c",))
        self.assertEqual(
            judge_any_one(partly, allow_unknown=False),
            Result.warned(
                "warnings are only partly treated as errors: a and b are set, not c",
                "enable --pedantic",
                cause="core-only",
            ),
        )

    def test_a_requirement_holds_what_it_is_made_with(self) -> None:
        """`required` runs at import for the tables, so it is asked here (upstream #762)."""
        strict = pattern("--strict", r"--strict\b")
        self.assertEqual(required(strict), Requirement(name="--strict", runs=strict.regex))

        def cancelled(_setting: object, _facts: object) -> str:
            return "cancelled"

        def noted(_setting: object, _facts: object) -> str:
            return "noted"

        made = required(strict, in_files=False, cancelled=cancelled, noted=noted, aspect=ANALYSIS)
        self.assertEqual((made.cancelled, made.noted, made.aspect), (cancelled, noted, ANALYSIS))
        self.assertIsNotNone(made.in_files)
        self.assertIsNone(made.in_files.search("lint --strict"))  # type: ignore[union-attr]  # asserted not None above

    def test_a_tool_s_run_meets_only_a_requirement_for_what_it_provides(self) -> None:
        """biome's formatter and its linter share a name (upstream #762)."""
        linted = Requirement(name="biome lint", tools=("biome",), aspect=ANALYSIS)
        practice = replace(PRACTICE, requirements=always(linted))
        files = {**PYTHON, "app.js": "export const a = 1;\n"}
        found = Compiled(compiler=None, found=(("biome lint", (CI,)),), missing=())
        self.assertEqual(
            _ask(practice, files, "npx biome lint ."), _answer(practice, answer=Answer.YES, compiled=(found,))
        )
        missing = Compiled(compiler=None, found=(), missing=("biome lint",))
        self.assertEqual(_ask(practice, files, "npx biome format ."), _answer(practice, compiled=(missing,)))

    def test_one_that_does_not_apply_is_skipped(self) -> None:
        skipped = replace(PRACTICE, skipped=lambda facts: "nothing to check" if facts.all else None)
        expected = _answer(skipped, answer=Answer.IMPOSSIBLE, skipped="nothing to check")
        self.assertEqual(_ask(skipped, PYTHON, "lint --strict ."), expected)

    def test_what_one_not_met_falls_short_of(self) -> None:
        """A requirement met only where CI cannot fail, and a tool that would meet it, configured but never run."""
        found = _ask(PRACTICE, {**PYTHON, **MYPY_SETTINGS}, "lint --strict .", "lint --pedantic . || true")
        expected = _answer(
            compiled=(ONE_FOUND,), idle=(("mypy", ("mypy.ini",)),), advisory=(("--pedantic", "|| true"),)
        )
        self.assertEqual(found, expected)

    def test_one_that_forbids_settings_names_neither(self) -> None:
        forbidding = replace(PRACTICE, forbids=True)
        found = _ask(forbidding, {**PYTHON, **MYPY_SETTINGS}, "lint --strict .", "lint --pedantic . || true")
        self.assertEqual(found, _answer(forbidding, compiled=(ONE_FOUND,)))

    def test_each_compiler_is_asked_its_own_requirements(self) -> None:
        """What the project holds decides them too."""
        by_compiler = {"gcc": (STRICTLY, Requirement(name="built", found=_gcc_build)), "msvc": (PEDANTIC,)}
        practice = replace(
            PRACTICE,
            compilers=lambda _facts: ("gcc", "msvc"),
            requirements=lambda facts, compiler: by_compiler.get(compiler or "", ()) if facts.all else (),
        )
        compiled = (
            Compiled(compiler="gcc", found=(("--strict", (CI,)), ("built", ("the gcc build",))), missing=()),
            Compiled(compiler="msvc", found=(), missing=("--pedantic",)),
        )
        found = _ask(practice, PYTHON, "lint --strict .", "lint --pedantic . || true")
        self.assertEqual(found, _answer(practice, compiled=compiled, advisory=(("--pedantic", "|| true"),)))

    def test_what_is_found_is_shown_when_all_of_it_says_what(self) -> None:
        found = (("standard", ("file 0", "file 1")),)
        cases: dict[tuple[str | None, ...], tuple[tuple[str, str], ...]] = {
            ("c11", "c17"): (("standard", "c11"),),
            ("c11", None): (),
        }
        for said, shown in cases.items():
            with self.subTest(said=said):
                standard = Requirement(name="standard", found=_saying(said))
                practice = replace(PRACTICE, requirements=always(standard))
                compiled = Compiled(compiler=None, found=found, missing=(), shown=shown)
                expected = _answer(practice, answer=Answer.YES, compiled=(compiled,))
                self.assertEqual(_ask(practice, PYTHON, "true"), expected)

    def test_a_unit_is_asked_what_reaches_it(self) -> None:
        """mypy runs on one unit: the other names what meets the requirement elsewhere; the project has it."""
        answers = {
            None: _answer(answer=Answer.YES, compiled=(BOTH_FOUND,)),
            "app": _answer(unit="app", answer=Answer.YES, compiled=(BOTH_FOUND,)),
            "lib": _answer(unit="lib", compiled=(ONE_FOUND,), unreached=("--pedantic",)),
        }
        for unit, expected in answers.items():
            with self.subTest(unit=unit):
                self.assertEqual(_ask(PRACTICE, TWO_PYTHON_UNITS, "lint --strict .", "mypy app", unit=unit), expected)

    def test_the_parts_of_a_requirement_found_are_named_beside_those_missing(self) -> None:
        practice = replace(PRACTICE, requirements=always(PEDANTIC), parts=(STRICTLY, PEDANTIC))
        missing = Compiled(compiler=None, found=(), missing=("--pedantic",))
        expected = _answer(practice, compiled=(missing,), parts_found=("--strict",), parts_missing=("--pedantic",))
        self.assertEqual(_ask(practice, PYTHON, "lint --strict ."), expected)

    def test_a_run_that_cannot_fail_is_named_only_where_it_reaches(self) -> None:
        for unit, advisory in {"app": (("--pedantic", "|| true"),), "lib": ()}.items():
            with self.subTest(unit=unit):
                found = _ask(PRACTICE, TWO_PYTHON_UNITS, "lint --strict .", "mypy app || true", unit=unit)
                self.assertEqual(found, _answer(unit=unit, compiled=(ONE_FOUND,), advisory=advisory))

    def test_what_is_found_for_another_language_does_not_count(self) -> None:
        """Asked in a unit, it is met elsewhere: for the compiler that has it."""
        built = Requirement(name="built", found=_gcc_build_of_python)
        practice = replace(
            PRACTICE,
            compilers=lambda _facts: ("gcc", "msvc"),
            requirements=lambda facts, compiler: (built,) if compiler and facts.all else (),
        )
        files = {**PYTHON, "run.sh": "#!/bin/sh\necho hi\n"}
        met = Compiled(compiler="gcc", found=(("built", ("the gcc build",)),), missing=())
        missing = (
            Compiled(compiler="gcc", found=(), missing=("built",)),
            Compiled(compiler="msvc", found=(), missing=("built",)),
        )
        self.assertEqual(_ask(practice, files, "true"), _answer(practice, compiled=(met, missing[1])))
        for_shell = _answer(practice, language="Shell", compiled=missing)
        self.assertEqual(_ask(practice, files, "true", language="Shell"), for_shell)
        in_unit = _ask(practice, files, "true", language="Shell", unit=".")
        self.assertEqual(in_unit, replace(for_shell, unreached=("built",)))

    def test_a_run_that_may_not_happen_makes_only_one_not_met_unknown(self) -> None:
        maybe = {"run": "lint --pedantic .", "if": "vars.V"}
        met = _ask(PRACTICE, PYTHON, "lint --strict --pedantic .", maybe)
        self.assertEqual(met, _answer(answer=Answer.YES, compiled=(BOTH_FOUND,)))
        unknown = _answer(answer=Answer.UNKNOWN, compiled=(ONE_FOUND,), unknowns=("lint --pedantic .: vars.V",))
        self.assertEqual(_ask(PRACTICE, PYTHON, "lint --strict .", maybe), unknown)

    def test_what_hides_another_language_s_commands_is_not_its_unknown(self) -> None:
        """CodeQL's autobuild finds no build for the C file: unknown for C, not for Python."""
        codeql = (
            {"uses": "github/codeql-action/init@v3", "with": {"languages": "c-cpp"}},
            {"uses": "github/codeql-action/autobuild@v3"},
            {"uses": "github/codeql-action/analyze@v3"},
        )
        practice = replace(PRACTICE, languages=frozenset({"Python", "C"}))
        files = {**PYTHON, "a.c": "int x;\n"}
        self.assertEqual(_ask(practice, files, "lint --strict .", *codeql), _answer(practice, compiled=(ONE_FOUND,)))
        for_c = _ask(practice, files, "lint --strict .", *codeql, language="C")
        self.assertEqual((for_c.answer, len(for_c.unknowns)) if for_c else None, (Answer.UNKNOWN, 1))

    def test_ci_that_is_not_read_hides_only_what_ci_could_meet(self) -> None:
        """A Jenkinsfile is recognised and not read (upstream #778): what only the build files meet stays known."""
        unread = {**PYTHON, "Jenkinsfile": "pipeline { agent any }\n"}
        by_files = Requirement(name="guard", found=_saying(()))
        cases = {
            "the build files alone": (by_files, 0),
            "a setting behind a build option": (Requirement(name="guard", found=_gcc_build_behind_an_option), 1),
            "a command": (STRICTLY, 1),
            "a tool's run": (Requirement(name="mypy", tools=("mypy",)), 1),
        }
        for name, (requirement, unknowns) in cases.items():
            with self.subTest(name):
                found = _ask(_of_gcc(requirement), unread, "true")
                self.assertEqual(len(found.unknowns) if found else None, unknowns)
        # Settings it reads that do not parse are still unknown.
        reading = replace(PRACTICE, reads=("mypy",), requirements=always(by_files))
        found = _ask(reading, {**unread, "mypy.ini": "[mypy\n"}, "true")
        self.assertEqual(
            [unknown.partition(":")[0] for unknown in found.unknowns] if found else None, ["the mypy settings"]
        )

    def test_a_setting_behind_options_no_ci_build_sets_is_named_with_what_would_build_it(self) -> None:
        """Upstream #772: an option counts by what a CI configure sets, else by its default; other switches hold."""
        options = 'project(x NONE)\noption(GUARDED "" OFF)\noption(PLAIN "" ON)\noption(KEPT "" ON)\n'
        files = {**PYTHON, "CMakeLists.txt": options}
        guard = Requirement(name="guard", found=_behind("GUARDED", "NOT PLAIN", "KEPT", "NOT GUARDED_BY_NO_OPTION"))
        practice = replace(PRACTICE, requirements=always(guard, STRICTLY))
        definitions = ("-DGUARDED=ON", "-DPLAIN=OFF")
        expected = (("guard", "the build", definitions), ("guard", "a preset", definitions))
        found = _ask(practice, files, "true")
        self.assertEqual((found.answer, found.switched_off) if found else None, (Answer.NO, expected))
        # One of the two set: the other still keeps it out of the build.
        half = _ask(practice, files, "cmake -B b -DGUARDED=ON")
        partly = (("guard", "the build", ("-DPLAIN=OFF",)), ("guard", "a preset", ("-DPLAIN=OFF",)))
        self.assertEqual(half.switched_off if half else None, partly)
        # Both set: found, with the other requirement still missing.
        met = _ask(practice, files, "cmake -B b -DGUARDED=ON -DPLAIN=OFF")
        self.assertEqual((met.answer, met.switched_off) if met else None, (Answer.NO, ()))
        self.assertEqual([name for name, _where in met.compiled[0].found] if met else None, ["guard"])
        # Each compiler is asked, by what is found for it.
        for_gcc = _ask(_of_gcc(Requirement(name="guard", found=_gcc_build_behind_an_option)), files, "true")
        self.assertEqual(for_gcc.switched_off if for_gcc else None, (("guard", "the gcc build", ("-DGUARDED=ON",)),))
        # A practice that forbids settings is told nothing of settings out of the build, here where CI runs one.
        forbidding = _ask(replace(practice, forbids=True), files, "lint --strict")
        self.assertEqual((forbidding.answer, forbidding.switched_off) if forbidding else None, (Answer.NO, ()))

    def test_a_requirement_not_asked_in_a_unit_hides_nothing_there(self) -> None:
        """mypy's settings do not parse: unknown where its requirement is asked, and only there."""
        in_app = replace(PEDANTIC, asked=lambda facts, at: bool(facts.all) and (at is None or at[1] == "app"))
        practice = replace(PRACTICE, requirements=always(STRICTLY, in_app))
        files = {**TWO_PYTHON_UNITS, "mypy.ini": "[mypy\n"}
        only_strict = Compiled(compiler=None, found=(("--strict", (CI,)),), missing=())
        expected = _answer(practice, unit="lib", answer=Answer.YES, compiled=(only_strict,))
        self.assertEqual(_ask(practice, files, "lint --strict .", unit="lib"), expected)
        in_app_answer = _ask(practice, files, "lint --strict .", unit="app")
        self.assertEqual(
            (in_app_answer.answer, len(in_app_answer.unknowns)) if in_app_answer else None, (Answer.UNKNOWN, 1)
        )

    def test_a_met_practice_names_the_settings_not_read_that_its_requirements_rest_on(self) -> None:
        """docs/rules.md section 1, rule 3: mypy's settings do not parse, where gcc's requirement on mypy is asked."""
        in_app = replace(PEDANTIC, asked=lambda facts, at: bool(facts.all) and (at is None or at[1] == "app"))
        practice = replace(
            PRACTICE,
            compilers=lambda _facts: ("gcc",),
            requirements=lambda facts, compiler: (STRICTLY, in_app) if compiler == "gcc" and facts.all else (),
        )
        files = {**TWO_PYTHON_UNITS, "mypy.ini": "[mypy\n"}

        def unsettled(practice: Practice, unit: str) -> tuple[str, ...] | None:
            found = _ask(practice, files, "lint --strict --pedantic .", unit=unit)
            return found.unread_settings() if found and found.answer is Answer.YES else None

        self.assertEqual([said.partition(":")[0] for said in unsettled(practice, "app") or ()], ["the mypy settings"])
        self.assertEqual(unsettled(practice, "lib"), ())
        # A command not read may add to what is met, never undo it.
        added = _ask(practice, TWO_PYTHON_UNITS, "lint --strict --pedantic .", "$X", unit="app")
        self.assertEqual(added.unread_settings() if added and added.unknowns else None, ())
        # A practice that forbids settings is in doubt by its answer already, met or not.
        for command in ("lint --strict --pedantic .", "lint ."):
            forbidding = _ask(replace(practice, forbids=True), files, command, unit="app")
            self.assertEqual(forbidding.unread_settings() if forbidding else None, ())


if __name__ == "__main__":
    unittest.main()
