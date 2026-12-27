"""`compiler-warnings`' cores (docs/rules.md section 2, #868): without the core FAIL, core but not the rest WARN."""

from __future__ import annotations

import unittest

import project_validator.checks  # noqa: F401 - registers every profile's practices
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.core import Result, Status
from project_validator.facts import Facts
from project_validator.facts.practices import Evidence, Practice, PracticeName, Wording, kept_defaults, known_practices
from project_validator.facts.scopes import Reached
from project_validator.policy import unknown
from project_validator.policy.practices import CORES, judge_warnings
from project_validator.questions import Answer
from project_validator.questions.practices import Compiled, PracticeAnswer
from tests.support import c_family_layouts_built_with, run_in_every_layout

_FLAGS = Practice(
    name=PracticeName.WARNINGS,
    languages=frozenset({"C++"}),
    requirements=lambda _facts, _compiler: (),
    words=Wording(kind="flags", separator=" "),
)


def _judged(
    language: str, *compiled: Compiled, answer: Answer = Answer.NO, allow_unknown: bool = False, **fields: object
) -> Result:
    given = PracticeAnswer(
        language=language,
        unit=str(fields.pop("unit", ".")),
        practice=_FLAGS,
        answer=answer,
        compiled=compiled,
        **fields,  # type: ignore[arg-type]  # the test passes fields of any type
    )
    return judge_warnings(given, allow_unknown=allow_unknown)


def _compiled(compiler: str | None, found: tuple[str, ...], missing: tuple[str, ...]) -> Compiled:
    return Compiled(compiler=compiler, found=tuple((name, ("CMakeLists.txt",)) for name in found), missing=missing)


def _asked() -> dict[str, set[str]]:
    """Each language's `compiler-warnings` requirement names, over the compilers a C family practice judges."""
    asked: dict[str, set[str]] = {}
    for practice in known_practices():
        if practice.name != PracticeName.WARNINGS or practice.any_one:
            continue
        for compiler in ("gcc", "clang", "msvc") if practice.compilers else (None,):
            names = {requirement.name for requirement in practice.requirements(Facts(()), compiler)}
            for language in practice.languages:
                asked.setdefault(language, set()).update(names)
    return asked


class TableTests(unittest.TestCase):
    def test_every_language_asking_more_than_one_setting_names_its_core(self) -> None:
        asked = _asked()
        self.assertEqual(sorted(language for language, names in asked.items() if len(names) > 1), sorted(CORES))

    def test_each_core_is_one_of_the_language_s_settings(self) -> None:
        asked = _asked()
        for language, core in CORES.items():
            with self.subTest(language=language):
                self.assertLessEqual(set(core), asked[language])


class JudgeTests(unittest.TestCase):
    def test_the_rest_without_the_core_fails(self) -> None:
        found = _judged("C++", _compiled("gcc", ("-Wextra", "-Wshadow"), ("-Wall", "-Wpedantic")))
        self.assertEqual(
            (found.status, found.message, found.details[0], found.causes),
            (Status.FAIL, "the core of the flags is missing: -Wall", "found -Wextra -Wshadow", ("no-core",)),
        )

    def test_the_core_without_the_rest_warns(self) -> None:
        found = _judged("C++", _compiled("gcc", ("-Wall",), ("-Wextra", "-Wshadow")))
        self.assertEqual(
            found,
            Result.warned(
                "missing flags: -Wextra, -Wshadow", "found -Wall", "enable -Wextra, -Wshadow", cause="core-only"
            ),
        )

    def test_each_compiler_asks_its_own_core(self) -> None:
        found = _judged(
            "C++", _compiled("gcc", ("-Wall",), ("-Wextra",)), _compiled("msvc", ("/permissive-",), ("/W4",))
        )
        self.assertEqual((found.status, found.message), (Status.FAIL, "the core of the flags is missing: /W4 for msvc"))

    def test_a_core_of_several_settings_needs_them_all(self) -> None:
        found = _judged("Scala", _compiled(None, ("-deprecation", "-Xlint or -Wunused"), ("-feature",)))
        self.assertEqual((found.status, found.message), (Status.FAIL, "the core of the flags is missing: -feature"))

    def test_with_the_defaults_as_the_core_any_setting_found_warns(self) -> None:
        found = _judged("Rust", _compiled(None, ("clippy::pedantic",), ("cargo clippy", "-D warnings")))
        self.assertEqual(found.status, Status.WARN)

    def test_a_language_asking_one_setting_has_no_row(self) -> None:
        """Its one setting is its core: found nothing, it fails before any core is asked; without a row no core is
        asked."""
        self.assertNotIn("PHP", CORES)
        found = _judged("PHP", _compiled(None, ("error_reporting = E_ALL",), ("display_errors",)))
        self.assertEqual(found.status, Status.WARN)


class OtherOutcomesTests(unittest.TestCase):
    """The outcomes before any core is asked, each with all it says (CI's mutation run maps this file to the judge)."""

    NONE = _compiled(None, (), ("-Wall", "-Wextra"))

    def test_all_found_passes_with_the_notes(self) -> None:
        found = _judged("C++", _compiled(None, ("-Wall",), ()), answer=Answer.YES, notes=("a note",))
        self.assertEqual(found, Result.passed("strict flags are enabled: -Wall").noted("a note"))

    def test_an_unknown_is_one_unless_allowed(self) -> None:
        unread = ("ci.yml: not read",)
        found = _judged("C++", self.NONE, answer=Answer.UNKNOWN, unknowns=unread)
        self.assertEqual(found, unknown("whether the strict flags are enabled", unread, "enable -Wall -Wextra"))
        allowed = _judged("C++", self.NONE, answer=Answer.UNKNOWN, unknowns=unread, allow_unknown=True)
        self.assertEqual(allowed.message, "no flags found; enable at least -Wall -Wextra")

    def test_flags_reaching_none_of_a_unit_name_it(self) -> None:
        found = _judged("C++", self.NONE, unreached=("-Wall",), unit="lib")
        self.assertEqual(found.message, "no flags reach the C++ files in lib")

    def test_flags_reaching_none_of_the_files_fail_with_the_hint_and_why(self) -> None:
        found = _judged("C++", self.NONE, unreached=("-Wall",))
        expected = ("enable -Wall -Wextra", "-Wall is found but reaches none of the C++ files here")
        self.assertEqual(
            (found.status, found.message, found.details), (Status.FAIL, "no flags reach the C++ files here", expected)
        )

    def test_none_found_fails_with_the_hint_and_why(self) -> None:
        found = _judged("C++", self.NONE, lacking=(("-Wall", ("a.cpp",)),))
        self.assertEqual(
            found,
            Result.failed(
                "no flags found; enable at least -Wall -Wextra", "enable -Wall -Wextra", "-Wall: missing in a.cpp"
            ),
        )


class CheckTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(
            self, compiler_warnings, files, c_family_layouts_built_with(compiler_warnings, "CMake")
        )

    def test_c_plus_plus_flags_without_wall_fail(self) -> None:
        result = self._run({"CMakeLists.txt": "add_compile_options(-Wextra -Wshadow)\n"})
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("the core of the compiler warning flags is missing: -Wall", result.message)

    def test_wall_alone_warns(self) -> None:
        self.assertEqual(self._run({"CMakeLists.txt": "add_compile_options(-Wall)\n"}).status, Status.WARN)


class KeptDefaultsTests(unittest.TestCase):
    """Where warnings are on by default, each unit no lowering setting reaches keeps them (#869, #870)."""

    def test_each_unit_not_lowered_keeps_them(self) -> None:
        units = [
            ("a/A.csproj", Reached("MSBuild", frozenset({"a/A.csproj"}))),
            ("b/B.csproj", Reached("MSBuild", frozenset({"b/B.csproj"}))),
        ]
        self.assertEqual(
            list(kept_defaults(units, ["b/B.csproj"], lowering=True)),
            [Evidence("a/A.csproj", reached=units[0][1])],
        )

    def test_with_no_unit_read_the_build_keeps_them_unless_a_setting_lowers_them(self) -> None:
        self.assertEqual(
            (list(kept_defaults([], [], lowering=False)), list(kept_defaults([], [], lowering=True))),
            ([Evidence("CI")], []),
        )
