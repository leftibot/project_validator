"""Compiler flags in a command that compiles nothing earn nothing (upstream #576): an option that only prints
(`cmake -Werror --version`), or a compile line whose inputs are all `/dev/null` or missing files."""

from __future__ import annotations

import unittest

from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.sanitizers import sanitizers
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Check, Status
from project_validator.facts import Command
from project_validator.facts.tools import _compiler_inputs, checks_nothing
from tests.support import facts_with_steps, github_job, make_context, temp_project

CPP = {
    "CMakeLists.txt": "cmake_minimum_required(VERSION 3.20)\nproject(x CXX)\nadd_executable(x main.cpp)\n",
    "main.cpp": "int main() {}\n",
}
_WARNINGS = "-Wall -Wextra -Wpedantic -Wshadow -Wconversion"


def _status(check: Check, *steps: str) -> Status:
    with temp_project({**CPP, **github_job("ubuntu-latest", *steps)}) as root:
        return check.run(make_context(root)).status


def _cpp_status(check: Check, *steps: str) -> Status:
    """The status of `check` for the project's C++ alone."""
    with temp_project({**CPP, **github_job("ubuntu-latest", *steps)}) as root:
        result = check.run(make_context(root))
    return next(place.result.status for place in result.places if place.ecosystem == "C++")


class CompilesNothingTests(unittest.TestCase):
    def test_flags_on_a_line_that_compiles_nothing_earn_nothing(self) -> None:
        """`cmake -Werror --version`; `g++ --coverage -fsanitize=address,undefined /dev/null`."""
        for line in ("cmake -Werror --version", f"g++ -Werror {_WARNINGS} /dev/null", "g++ -Werror -o x gone.cpp"):
            with self.subTest(line=line):
                self.assertNotEqual(_cpp_status(warnings_as_errors, line), Status.PASS)
        for line in ("g++ --coverage -fsanitize=address,undefined /dev/null", "clang++ -fsanitize=address -c gone.cc"):
            with self.subTest(line=line):
                self.assertNotEqual(_status(sanitizers, line), Status.PASS)
        self.assertNotEqual(_status(compiler_warnings, f"g++ {_WARNINGS} /dev/null"), Status.PASS)

    def test_the_same_flags_on_a_real_compile_line_count(self) -> None:
        self.assertEqual(_status(sanitizers, "g++ --coverage -fsanitize=address,undefined -o x main.cpp"), Status.PASS)
        self.assertEqual(_status(compiler_warnings, f"g++ {_WARNINGS} main.cpp"), Status.PASS)
        self.assertEqual(
            _cpp_status(warnings_as_errors, f"g++ -Werror {_WARNINGS} -c main.cpp -o build/main.o"), Status.PASS
        )
        # A file an earlier step of the job makes is there when the compiler runs.
        made = ("echo 'int main() {}' > gen.cpp", "g++ -fsanitize=address,undefined -o app gen.cpp")
        self.assertEqual(_status(sanitizers, *made), Status.PASS)

    def test_why_a_command_checks_nothing(self) -> None:
        facts = facts_with_steps(CPP, "g++ -Werror -o out/app /dev/null missing.cpp", "cmake --version", "g++ main.cpp")
        reasons = {command.line: checks_nothing(command, facts) for command in facts.of(Command)}
        self.assertEqual(
            reasons["g++ -Werror -o out/app /dev/null missing.cpp"],
            "no input it compiles is in the repository or made by an earlier step of its job: /dev/null, missing.cpp",
        )
        self.assertEqual(reasons["cmake --version"], "it only prints its version")
        self.assertEqual(reasons["g++ main.cpp"], "")

    def test_a_command_of_no_ci_job_or_not_among_its_job_s_steps_is_judged_by_the_job_s_steps(self) -> None:
        """Local automation's commands are of no CI job; a command not among its job's steps follows them all."""
        facts = facts_with_steps(CPP, "echo 'int main() {}' > gen.cpp")
        [made] = facts.of(Command)
        missing = "no input it compiles is in the repository or made by an earlier step of its job: gen.cpp"
        for job, reason in (("(local)", missing), (made.job, "")):
            with self.subTest(job=job):
                compile_line = Command(origin=made.origin, job=job, argv=("g++", "gen.cpp"), line="g++ gen.cpp")
                self.assertEqual(checks_nothing(compile_line, facts), reason)

    def test_the_inputs_of_a_compile_line(self) -> None:
        for argv, inputs in (
            (("g++", "-o", "app", "-I", "include", "-x", "c++", "main.cpp", "-lfoo"), ("main.cpp",)),
            (("clang++-18", "-include", "pch.h", "-c", "a.cc", "b.cc"), ("a.cc", "b.cc")),
            (("cl", "/W4", "/EHsc", "main.cpp"), ("main.cpp",)),
            (("cl", "/Foobj", "main.cpp"), ("main.cpp",)),  # a capital, then lower case
            (("gcc", "-"), ()),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(_compiler_inputs(argv), inputs)
