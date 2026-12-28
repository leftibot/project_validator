"""Native code another ecosystem's build compiles (upstream #186), such as an R package's `src/` or a gem's `ext/`.

Checks that need a C/C++ build of its own skip it, naming the host build; hygiene checks still judge it, and flags
checks read the flags the host build passes (`Makevars`, `extconf.rb`).
"""

from __future__ import annotations

import unittest

from project_validator.checks.ci_build_types import ci_build_types
from project_validator.checks.compile_commands import compile_commands
from project_validator.checks.compiler_extensions import compiler_extensions
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.hardening import hardening
from project_validator.checks.sanitizers import sanitizers
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Check, Placed, Result, Status
from project_validator.facts.structure import host_built
from tests.support import make_context, run_check, temp_project

WORKFLOW = """\
on: push
jobs:
  check:
    runs-on: ${{ matrix.os }}
    strategy:
      matrix:
        os: [ubuntu-latest, macos-latest, windows-latest]
    steps:
      - uses: actions/checkout@v4
      - uses: r-lib/actions/setup-r@v2
      - uses: r-lib/actions/check-r-package@v2
"""
R_PACKAGE = {
    "DESCRIPTION": "Package: shop\nVersion: 0.1.0\nTitle: Prices\nLicense: MIT\n",
    "NAMESPACE": "useDynLib(shop)\n",
    "R/prices.R": "price <- function(x) .Call(price_c, x)\n",
    "src/prices.cpp": "int price(int x) { return x; }\n",
    ".github/workflows/check.yml": WORKFLOW,
}
GEM = {
    "Gemfile": 'source "https://rubygems.org"\ngemspec\n',
    "fast.gemspec": 'Gem::Specification.new { |s| s.name = "fast"; s.extensions = ["ext/fast/extconf.rb"] }\n',
    "lib/fast.rb": 'require "fast/fast"\n',
    "ext/fast/fast.c": "void Init_fast(void) {}\n",
    "ext/fast/extconf.rb": "require 'mkmf'\n$CFLAGS << ' -Wall -Wextra -Werror'\ncreate_makefile('fast/fast')\n",
}


def _place(result: Result, language: str) -> Placed:
    found = [place for place in result.places if place.ecosystem == language]
    assert len(found) == 1, result  # noqa: S101 - one place per language here
    return found[0]


class HostBuiltTests(unittest.TestCase):
    def test_native_code_with_no_build_of_its_own_belongs_to_its_unit_s_build(self) -> None:
        with temp_project(R_PACKAGE) as root:
            self.assertEqual(host_built(make_context(root).facts), {(".", "C++"): "R package"})
        with temp_project({**R_PACKAGE, "src/CMakeLists.txt": "project(p CXX)\n"}) as root:
            self.assertEqual(host_built(make_context(root).facts), {})  # a C++ build of its own
        with temp_project({"src/main.cpp": "int main() {}\n"}) as root:
            self.assertEqual(host_built(make_context(root).facts), {})  # no build at all: judged as it is

    def test_the_checks_of_a_cxx_build_of_its_own_skip_it(self) -> None:
        for check in (ci_build_types, compiler_extensions, compile_commands):
            with self.subTest(check=check.name):
                place = _place(run_check(check, R_PACKAGE), "C++")
                self.assertEqual(place.result.status, Status.SKIP, place.result)
                self.assertIn("built by its R package build, not a C or C++ build of its own", place.result.message)

    def test_the_hygiene_checks_still_judge_it(self) -> None:
        self.assertEqual(_place(run_check(static_analysis, R_PACKAGE), "C++").result.status, Status.FAIL)

    def test_the_flags_the_host_build_passes_are_read(self) -> None:
        makevars = {**R_PACKAGE, "src/Makevars": "PKG_CXXFLAGS = -Wall -Wextra -Wpedantic -Wshadow -Wconversion\n"}
        self.assertEqual(_place(run_check(compiler_warnings, makevars), "C++").result.status, Status.PASS)
        self.assertEqual(_place(run_check(compiler_warnings, R_PACKAGE), "C++").result.status, Status.FAIL)
        hardened = {**R_PACKAGE, "src/Makevars": "PKG_CPPFLAGS = -D_FORTIFY_SOURCE=2\n"}
        self.assertNotEqual(_place(run_check(hardening, hardened), "C++").result.status, Status.FAIL)
        self.assertEqual(_place(run_check(warnings_as_errors, GEM), "C").result.status, Status.PASS)


if __name__ == "__main__":
    unittest.main()


def _rebuilt() -> tuple[Check, Check, Check]:
    """ci-build-types, sanitizers and compiler-warnings, built again from their parts."""
    from project_validator.facts.axes import handled
    from project_validator.judging import answered_check
    from project_validator.policy.platforms import judge_build_types
    from project_validator.questions.platforms import platform_answers

    build_types = answered_check(
        name=ci_build_types.name,
        description="",
        languages=handled(compiled=True),
        answers=platform_answers,
        judge=judge_build_types,
    )
    return build_types, *_rebuilt_practices()


def _rebuilt_practices() -> tuple[Check, Check]:
    from project_validator.checks.compiler_warnings import _answers
    from project_validator.checks.compiler_warnings import _judge as judge_warnings
    from project_validator.checks.sanitizers import _judge as judge_sanitizers
    from project_validator.facts.practices import handled
    from project_validator.judging import answered_check
    from project_validator.questions.sanitizers import sanitizer_answers

    return (
        answered_check(
            name=sanitizers.name,
            description="",
            languages=handled(sanitizers.name),
            answers=sanitizer_answers,
            judge=judge_sanitizers,
        ),
        answered_check(
            name=compiler_warnings.name,
            description="",
            languages=compiler_warnings.languages_from,
            answers=_answers,
            judge=judge_warnings,
        ),
    )


class RunnerTests(unittest.TestCase):
    def test_a_check_built_at_test_time_skips_hosted_code_judges_and_passes_its_name_on(self) -> None:
        """`answered_check` builds each check's runner at import, where no mutant reaches it: built again here, it
        skips code another build compiles only for a check of a native build, calls the judge, and passes its own
        name on (sanitizers skips build-time Rust code by it), and names only the languages it judges (#738)."""
        from tests.test_skipped_files import BUILD_TIME, MIXED_WORKSPACE

        build_types, sanitizing, warning = _rebuilt()
        cmake = {"CMakeLists.txt": "project(p CXX)\nadd_executable(p main.cpp)\n", "main.cpp": "int main() {}\n"}
        hosted = "built by its R package build, not a C or C++ build of its own"
        none = "no sanitizers found; enable AddressSanitizer, UndefinedBehaviorSanitizer"
        for check, files, places in (
            (build_types, R_PACKAGE, [(".", Status.SKIP, hosted)]),
            (build_types, cmake, [(".", Status.FAIL, "no CI configuration found")]),
            (sanitizing, R_PACKAGE, [(".", Status.FAIL, none)]),
        ):
            with self.subTest(check=check.name, files=sorted(files)):
                found = run_check(check, files)
                self.assertEqual([(at.unit, at.result.status, at.result.message) for at in found.places], places)
        rust = run_check(sanitizing, MIXED_WORKSPACE)
        skipped = {at.unit for at in rust.places if at.result.message.startswith(f"{BUILD_TIME}: ")}
        self.assertEqual(skipped, {"helper", "mac", "w"})
        jvm = {"build.gradle": "plugins { id 'java' }\n", "src/A.java": "class A {}\n", "src/B.groovy": "class B {}\n"}
        self.assertTrue(run_check(warning, jvm).message.startswith("Java: "))
