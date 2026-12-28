"""Plain Make for C and C++ (upstream #470): compiler options, and the test goals and scripts CI runs (#482)."""

from __future__ import annotations

import posixpath
import unittest
from dataclasses import replace

from project_validator.build_systems.make import (
    Includes,
    Makefile,
    Rule,
    _directory,
    _recipe,
    _rule,
    _stem,
    _substituted,
    parse_makefile,
    read_makefile,
)
from project_validator.build_systems.model import C_FAMILY
from project_validator.build_systems.plain_make import _program
from project_validator.c_family.test_scripts import script
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.tests_run import tests_run
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.core import Result, Status
from project_validator.facts import Command, Origin, PartlyRead, Unknown
from project_validator.facts.build import Applies, CompilerOption
from project_validator.facts.conditions import ALWAYS
from project_validator.facts.structure import Unit
from project_validator.includes import Chain
from project_validator.runner import run_check
from tests.support import command, facts_with_steps, github_job, make_context, temp_project

C = frozenset({"C"})
CXX = frozenset({"C++"})

# antirez/kilo's Makefile, whole: the options are on the compiler's command line.
KILO = {
    "Makefile": "all: kilo\n\nkilo: kilo.c\n\t$(CC) -o kilo kilo.c -Wall -W -pedantic -std=c99\n\nclean:\n\trm kilo\n",
    "kilo.c": "int main(void) { return 0; }\n",
}
# Stockfish's src/Makefile, cut to its CXXFLAGS: set in tab-indented conditionals.
STOCKFISH_MAKEFILE = """\
ifeq ($(COMP),)
\tCOMP=gcc
endif
CXXFLAGS = $(ENV_CXXFLAGS) -Wall -Wcast-qual -fno-exceptions -std=c++17 $(EXTRACXXFLAGS)
ifeq ($(COMP),gcc)
\tcomp=gcc
\tCXX=g++
\tCXXFLAGS += -pedantic -Wextra -Wshadow -Wmissing-declarations
endif
ifeq ($(OS),Windows_NT)
\tCXXFLAGS += -DNOMINMAX
endif
build: config-sanity
\t$(MAKE) all
all: stockfish
stockfish: main.o
\t$(CXX) -o $@ main.o $(LDFLAGS)
config-sanity:
\t@echo "debug: '$(debug)'"
"""
STOCKFISH = {"src/Makefile": STOCKFISH_MAKEFILE, "src/main.cpp": "int main() {}\n"}


def _facts(files: dict[str, str]) -> tuple[object, ...]:
    return facts_with_steps(files).all


def _options(found: tuple[object, ...]) -> dict[tuple[str, str | None], list[Applies]]:
    options: dict[tuple[str, str | None], list[Applies]] = {}
    for fact in found:
        if isinstance(fact, CompilerOption):
            options.setdefault((fact.option, fact.target), []).append(fact.applies)
    return options


def _units(files: dict[str, str]) -> list[tuple[str, tuple[str, ...]]]:
    with temp_project(files) as root:
        return [(unit.directory, unit.build_systems) for unit in make_context(root).facts.of(Unit)]


class WindowsProgramTests(unittest.TestCase):
    """A program named with a Windows folder or suffix is the program (#857: `facts.arguments.program`)."""

    def test_a_recipe_line_s_compiler_by_its_name(self) -> None:
        for line in (
            "@gcc -c a.c",
            "-gcc -c a.c",
            "gcc -c a.c",
            "gcc.exe -c a.c",
            "C:\\mingw\\bin\\gcc -c a.c",
            "@$(Q)/usr/bin/gcc -c a.c",
        ):
            with self.subTest(line=line):
                self.assertEqual(_program(line), "gcc")

    def test_a_variable_only_in_the_program_s_windows_folder_still_names_it(self) -> None:
        origin = Origin(path="Makefile")
        self.assertNotIsInstance(_recipe("$(TOOLS)\\bin\\gen.exe x", origin), Unknown)
        self.assertIsInstance(_recipe("$(GEN) x", origin), Unknown)


class MakefileReadingTests(unittest.TestCase):
    def test_a_target_specific_assignment_is_kept_apart_from_the_rules(self) -> None:
        """A target-specific `usan: CFLAGS = …` is not a rule and adds no prerequisites."""
        makefile = parse_makefile("usan: CFLAGS = -fsanitize=undefined\nall:\n\techo\n")
        self.assertEqual((makefile.default, sorted(makefile.rules)), ("all", ["all"]))
        [(targets, assignment, when)] = makefile.targeted
        self.assertEqual(
            (targets, assignment.name, assignment.value, when), (("usan",), "CFLAGS", "-fsanitize=undefined", ALWAYS)
        )

    def test_echo_s_output_is_its_words_and_another_command_s_is_unknown(self) -> None:
        """`TESTS != echo *.sh` names the scripts the shell's glob matches."""
        makefile = parse_makefile("TESTS != echo *.sh\nSYSTEM != uname -s | tr A-Z a-z\n")
        self.assertEqual([setting.text for setting, _ in makefile.variables["TESTS"]], ["*.sh"])
        self.assertNotIn("SYSTEM", makefile.variables)


def _included(files: dict[str, str], path: str = "Makefile") -> Makefile:
    """The makefile at `path`, reading the includes it names from `files`."""
    includes = Includes(posixpath.dirname(path), files.__contains__, files.__getitem__)
    return parse_makefile(files[path], includes=includes, chain=Chain.start(path))


class IncludeTests(unittest.TestCase):
    def test_an_include_is_read_from_the_makefile_s_directory_in_the_builds_that_name_it(self) -> None:
        """`CONF` is ci.mk only in CI, where the include is not read: dev.mk alone is (#816)."""
        files = {
            "src/Makefile": "ifdef CI\nCONF = ci.mk\nelse\nCONF = dev.mk\nendif\nifndef CI\ninclude $(CONF)\nendif\n"
            "include a.mk b.mk\n",
            "src/ci.mk": "C = ci\n",
            "src/dev.mk": "D = dev\n",
            "src/a.mk": "A = 1\n",
            "src/b.mk": "B = 2\n",
        }
        makefile = _included(files, "src/Makefile")
        self.assertEqual(makefile.includes, ["ci.mk", "dev.mk", "a.mk", "b.mk"])
        read = {name: [value.text for value, _ in makefile.variables.get(name, [])] for name in "CDAB"}
        self.assertEqual(read, {"C": [], "D": ["dev"], "A": ["1"], "B": ["2"]})

    def test_each_refused_include_is_a_problem_but_a_missing_one_is_not(self) -> None:
        files = {"Makefile": "include Makefile a.mk\n-include deps.d\n", "a.mk": "A = 1\ninclude Makefile\n"}
        makefile = _included(files)
        cycles = ["Makefile includes itself, through Makefile", "Makefile includes itself, through Makefile → a.mk"]
        self.assertEqual(makefile.problems, cycles)
        self.assertIn("A", makefile.variables)

    def test_what_make_rejects_is_kept_for_every_file_read(self) -> None:
        makefile = _included({"Makefile": "include a.mk\nifdef X\n", "a.mk": "ifeq (1,1)\n"})
        rejected = [(path, error.message) for path, error in makefile.errors]
        never_closed = "is never closed with endif"
        self.assertEqual(rejected, [("Makefile", f"the ifdef {never_closed}"), ("a.mk", f"the ifeq {never_closed}")])

    def test_without_a_chain_no_include_is_read(self) -> None:
        files = {"a.mk": "A = 1\n"}
        makefile = parse_makefile("include a.mk\n", includes=Includes("", files.__contains__, files.__getitem__))
        self.assertNotIn("A", makefile.variables)

    def test_a_project_makefile_s_includes_are_beside_it_and_it_is_no_automake_file(self) -> None:
        files = {"src/Makefile": "include flags.mk\nall:\n\t$(AM_V_CC)cc\n", "src/flags.mk": "F = 1\n"}
        with temp_project(files) as root:
            makefile = read_makefile(make_context(root), "src/Makefile")
        self.assertIn("F", makefile.variables)
        self.assertNotIn("AM_V_CC", makefile.variables)

    def test_a_recipe_line_after_a_rule_in_no_build_belongs_to_no_rule(self) -> None:
        for text in (
            "all:\n\ta\nvpath x y\nifeq (a,b)\nfoo:\nendif\n\tb\n",
            "ifeq (a,b)\nfoo:\nendif\n\tb\nall:\n\ta\n",
        ):
            with self.subTest(text=text):
                recipes = {
                    name: [step.text for step in rule.recipe] for name, rule in parse_makefile(text).rules.items()
                }
                self.assertEqual(recipes, {"all": ["a"]})


class RecognitionTests(unittest.TestCase):
    def test_a_makefile_that_compiles_c_is_the_c_build_system(self) -> None:
        self.assertEqual(_units(KILO), [(".", ("Make",))])

    def test_a_makefile_that_runs_only_other_tools_is_no_build_system(self) -> None:
        files = {"Makefile": "docs:\n\tdoxygen\nlint:\n\tclang-tidy a.c\n", "a.c": "", "CC.md": ""}
        self.assertEqual(_units(files), [(".", ())])

    def test_flags_variables_and_rules_from_sources_show_a_build(self) -> None:
        """By make's own rules: `CFLAGS` set, an implicit rule's prerequisites, a pattern or suffix rule."""
        makefiles = ("CFLAGS = -O2\napp: app.o\n", "app: app.c\n", "%.o: %.cpp\n\t$(COMPILE)\n", ".c.o:\n")
        for makefile in (*makefiles, "app:\n\t@$(Q)/usr/bin/gcc -o app main.c\n"):
            with self.subTest(makefile=makefile):
                self.assertEqual(_units({"Makefile": makefile, "app.c": ""}), [(".", ("Make",))])

    def test_a_makefile_below_another_build_is_part_of_its_unit(self) -> None:
        """A makefile under a CMake project is no unit of its own; one with no build above it is."""
        files = {"CMakeLists.txt": "project(json)\n", "tests/Makefile": KILO["Makefile"], "tests/kilo.c": "int x;\n"}
        self.assertEqual(_units(files), [(".", ("CMake",))])
        self.assertEqual(_units(STOCKFISH), [(".", ()), ("src", ("Make",))])

    def test_ldflags_alone_is_no_c_build(self) -> None:
        """Go makefiles set LDFLAGS for `go build -ldflags`."""
        files = {"Makefile": "LDFLAGS := -X main.version=1\nbuild:\n\tgo build -ldflags '$(LDFLAGS)'\n", "a.c": ""}
        self.assertEqual(_units(files), [(".", ())])


class OptionTests(unittest.TestCase):
    def test_the_options_of_a_recipe_s_compiler_command(self) -> None:
        options = _options(_facts(KILO))
        self.assertEqual(options[("-Wall", None)], [Applies(languages=C)])
        self.assertIn(("-W", None), options)
        self.assertNotIn(("-o", None), options)

    def test_flags_set_in_conditionals_hold_where_the_branch_does(self) -> None:
        options = _options(_facts(STOCKFISH))
        self.assertEqual(options[("-Wall", None)], [Applies(languages=CXX)])
        # COMP is gcc when the command line leaves it empty or names gcc.
        requirements = {applies.requires for applies in options[("-Wextra", None)]}
        self.assertEqual(requirements, {frozenset({"$(COMP) == "}), frozenset({"NOT $(COMP) == ", "$(COMP) == gcc"})})
        self.assertEqual(options[("-DNOMINMAX", None)], [Applies(platforms=frozenset({"windows"}), languages=CXX)])

    def test_every_kind_of_assignment_sets_flags(self) -> None:
        makefile = "CFLAGS ?= -O2\nCFLAGS += -Wshadow\nCPPFLAGS := -DNDEBUG\nLDFLAGS = -Wl,-z,relro\napp: app.o\n"
        found = [fact for fact in _facts({"Makefile": makefile, "app.c": ""}) if isinstance(fact, CompilerOption)]
        options = {(fact.option, fact.applies.languages, fact.linking) for fact in found}
        both = frozenset({"C", "C++"})
        linked = ("-Wl,-z,relro", C_FAMILY, True)
        expected = {("-O2", C, False), ("-Wshadow", C, False), ("-DNDEBUG", both, False), linked}
        self.assertEqual(options, expected)

    def test_an_included_makefile_is_read_in_place(self) -> None:
        """Its definitions come at the include line: a later `+=` appends to them, a later `=` replaces them, and one
        it makes adds to the includer's (#816)."""
        cases = {
            "before": ("include config.mk\nCFLAGS += -Wall\n", "CFLAGS = -O2 -Werror\n", {"-O2", "-Werror", "-Wall"}),
            "after": ("CFLAGS = -O2\ninclude config.mk\n", "CFLAGS += -Werror\n", {"-O2", "-Werror"}),
            "replaced": ("include config.mk\nCFLAGS = -Wall\n", "CFLAGS = -Werror\n", {"-Wall"}),
        }
        for case, (makefile, included, expected) in cases.items():
            with self.subTest(case=case):
                files = {"Makefile": f"{makefile}app: app.o\n", "config.mk": included, "app.c": ""}
                self.assertEqual({option for option, _ in _options(_facts(files))}, expected)

    def test_a_target_s_own_flags_are_set_on_it(self) -> None:
        makefile = "CFLAGS = -O3\nifdef CI\nusan: CFLAGS = $(CFLAGS) -fsanitize=undefined\nendif\n"
        makefile += "build: OBJ := -x\napp: app.o\n"
        options = _options(_facts({"Makefile": makefile, "app.c": ""}))
        self.assertEqual(
            options[("-fsanitize=undefined", "usan")], [Applies(languages=C, requires=frozenset({"defined CI"}))]
        )
        self.assertNotIn(("-x", "build"), options)

    def test_what_a_shell_command_prints_is_noted_and_the_rest_read(self) -> None:
        makefile = "CFLAGS = -Wall $(shell pkg-config --cflags libpng)\napp: app.o\n"
        found = _facts({"Makefile": makefile, "app.c": ""})
        self.assertEqual(list(_options(found)), [("-Wall", None)])
        notes = [fact.reason for fact in found if isinstance(fact, PartlyRead)]
        self.assertEqual(notes, ["what a $(shell …) prints is not known; the other options are read"])

    def test_a_makefile_make_rejects_is_read_as_far_as_it_goes_and_noted(self) -> None:
        found = _facts({"Makefile": "CFLAGS = -Wall\nifdef DEBUG\nCFLAGS += -g\n", "app.c": ""})
        self.assertIn(("-Wall", None), _options(found))
        notes = [(fact.subject, fact.reason) for fact in found if isinstance(fact, PartlyRead)]
        self.assertEqual(notes, [("the file Makefile", "the ifdef is never closed with endif")])

    def test_an_included_makefile_make_rejects_is_noted_too(self) -> None:
        """Its errors are noted against it, read once with the makefile including it (#855)."""
        files = {
            "Makefile": "include config.mk\nCFLAGS += -g\napp: app.o\n",
            "config.mk": "CFLAGS = -Wall\nifeq ($(X),1)\n",
            "app.c": "",
        }
        found = _facts(files)
        self.assertIn(("-Wall", None), _options(found))
        notes = [(str(fact.origin), fact.subject, fact.reason) for fact in found if isinstance(fact, PartlyRead)]
        self.assertEqual(notes, [("config.mk:2", "the file config.mk", "the ifeq is never closed with endif")])

    def test_a_vendored_makefile_is_not_read_and_the_ones_after_it_are(self) -> None:
        files = {"external/Makefile": "CFLAGS = -Wvendored\n", "src/Makefile": "CFLAGS = -Wall\n", "src/app.c": ""}
        self.assertEqual(list(_options(_facts(files))), [("-Wall", None)])

    def test_the_makefile_s_warning_flags_count(self) -> None:
        """Stockfish's strict flags (upstream #487); `-W` is GCC's old spelling of `-Wextra`."""
        stockfish, kilo = (
            (STOCKFISH, "make -C src", "found -Wall -Wextra -Wpedantic -Wshadow"),
            (KILO, "make", "found -Wall -Wextra"),
        )
        for files, line, found in (stockfish, kilo):
            with self.subTest(found=found), temp_project({**files, **github_job("ubuntu-latest", line)}) as root:
                result = run_check(compiler_warnings, make_context(root))
            self.assertIn(found, " ".join(result.details))


class TestGoalTests(unittest.TestCase):
    def _tests_run(self, files: dict[str, str], *lines: str) -> Result:
        with temp_project({**files, **github_job("ubuntu-latest", *lines)}) as root:
            return run_check(tests_run, make_context(root))

    def test_a_test_goal_that_runs_a_test_program_runs_the_tests(self) -> None:
        """`test: tests` then `./$(CJSON_TEST)` runs a program built from test.c (cJSON)."""
        makefile = "CJSON_TEST = cJSON_test\nCFLAGS = -Wall\n$(CJSON_TEST): test.c\n\t$(CC) -o $@ test.c\n"
        makefile += "tests: $(CJSON_TEST)\ntest: tests\n\t./$(CJSON_TEST)\n"
        result = self._tests_run({"Makefile": makefile, "test.c": "", "cJSON.c": ""}, "make", "make test")
        self.assertEqual(result.status, Status.PASS, result.details)
        self.assertIn("run by make test", result.message)

    def test_a_test_goal_whose_recipe_runs_no_test_is_no_run(self) -> None:
        for recipe in ("@echo no tests yet", "python3 -m pytest -q"):
            with self.subTest(recipe=recipe):
                files = {"Makefile": f"CFLAGS = -Wall\ntest:\n\t{recipe}\n", "a.c": ""}
                result = self._tests_run(files, "make test")
                self.assertEqual(result.status, Status.FAIL, result.details)

    def test_a_makefile_kept_with_the_tests_runs_them_by_any_goal(self) -> None:
        """`cd regress && make` runs each `regress/*.sh` through the default goal (upstream #482)."""
        regress = 'TESTS != echo *.sh\nall: $(TESTS)\n$(TESTS):\n\t@env -i SHELL=/bin/sh sh -x "$@" >log 2>&1\n'
        files = {
            "Makefile": "CFLAGS = -Wall\n",
            "tmux.c": "int main(void) { return 0; }\n",
            "regress/Makefile": regress,
            "regress/kill.sh": "true\n",
        }
        result = self._tests_run(files, "make", "cd regress\nmake -j4")
        self.assertIn(
            "test goals of a makefile (make test, make check) that run tests: 1 file, run by make test",
            result.message,
        )

    def test_a_recipe_run_in_another_directory_runs_its_tests_there(self) -> None:
        """`make -C tests test` runs the recipe in tests/, where `./run.sh` is a test script."""
        files = {
            "Makefile": "CFLAGS = -Wall\n",
            "a.c": "int x;\n",
            "tests/Makefile": "check:\n\t./run.sh\n",
            "tests/run.sh": "",
        }
        result = self._tests_run(files, "make -C tests check")
        self.assertIn(
            "test goals of a makefile (make test, make check) that run tests: 1 file, run by make test",
            result.message,
        )


class TestScriptTests(unittest.TestCase):
    def test_a_test_script_ci_runs_runs_the_tests(self) -> None:
        """Test scripts run from src/ by relative path (`../tests/signature.sh`) count (Stockfish, upstream #482);
        another script leaves signature.sh unrun."""
        files = {**STOCKFISH, "tests/signature.sh": "./stockfish bench\n", "tests/instrumented.py": ""}
        for line, status in (
            ("../tests/signature.sh $benchref", Status.PASS),
            ("python3 ../tests/instrumented.py --none ./stockfish", Status.FAIL),
        ):
            job = github_job("ubuntu-latest", f"cd src\nmake -j4 ARCH=x86-64 build\n{line}")
            with self.subTest(line=line), temp_project({**files, **job}) as root:
                result = run_check(tests_run, make_context(root))
                self.assertEqual(result.status, status, result.message)
                self.assertIn("scripts kept with the tests (tests/*.sh) that CI runs: 1 file", result.message)

    def test_a_test_script_kept_in_the_unit_it_tests(self) -> None:
        files = {"src/Makefile": KILO["Makefile"], "src/kilo.c": KILO["kilo.c"], "src/tests/run.sh": "./kilo\n"}
        with temp_project({**files, **github_job("ubuntu-latest", "make -C src", "src/tests/run.sh")}) as root:
            result = run_check(tests_run, make_context(root))
        self.assertIn(
            "scripts kept with the tests (tests/*.sh) that CI runs: 1 file, run by a test script", result.message
        )

    def test_the_file_a_command_runs(self) -> None:
        for line, path in (
            ("./tests/a.sh x", "tests/a.sh"),
            ("sh -x b.sh", "b.sh"),
            ("make", None),
            ("sh", None),
            # cmd.exe runs a batch file of the current folder by its bare name (#773), whatever its case.
            ("build.cmd", "build.cmd"),
            ("Build.CMD", "Build.CMD"),
            ("test.bat", "test.bat"),
            ("TEST.BAT", "TEST.BAT"),
            ("run.sh", None),
        ):
            with self.subTest(line=line):
                self.assertEqual(script(command(line)), path)
        self.assertIsNone(script(Command(origin=Origin(path="ci.yml"), job="job", argv=(), line="")))

    def test_an_interpreter_s_option_value_is_not_its_script(self) -> None:
        """`bash -o pipefail tests/run.sh` runs tests/run.sh, not `pipefail` (#837)."""
        for line, path in (
            ("bash -o pipefail tests/run.sh", "tests/run.sh"),
            ("sh -eo pipefail tests/run.sh", "tests/run.sh"),
            ("python3 -W error tests/t.py", "tests/t.py"),
            ("python3 -X dev -Werror tests/t.py", "tests/t.py"),
            ("perl -I lib t/a.t", "t/a.t"),
            ("ruby -I lib -r helper test/a.rb", "test/a.rb"),
            ("node --require ts-node/register test/a.js", "test/a.js"),
            ("bash -O extglob tests/run.sh", "tests/run.sh"),
            ("perl -Ilib t/a.t", "t/a.t"),
            ("node --require=ts-node/register test/a.js", "test/a.js"),
            ("tclsh -o tests/a.tcl", "tests/a.tcl"),
        ):
            with self.subTest(line=line):
                self.assertEqual(script(command(line)), path)

    def test_a_script_that_is_not_the_tests_runs_none(self) -> None:
        files = {**KILO, "scripts/build.sh": "", "tests/data.txt": ""}
        for line in ("./scripts/build.sh", "python3 -m tests", "sh -e", "cat tests/data.txt", "./tests/missing.sh"):
            with self.subTest(line=line), temp_project({**files, **github_job("ubuntu-latest", line)}) as root:
                result = run_check(tests_run, make_context(root))
            self.assertEqual(result.status, Status.FAIL, result.details)


class BuildOutputTests(unittest.TestCase):
    def test_a_project_built_only_by_its_makefile_is_not_asked_to_ignore_build(self) -> None:
        """Stockfish's makefile writes no build/ or out/ (upstream #484)."""
        with temp_project({**STOCKFISH, ".gitignore": "*.o\n"}) as root:
            result = run_check(vcs_ignore, make_context(root))
        self.assertEqual((result.status, result.message), (Status.PASS, ".gitignore ignores *.o"))
        with temp_project({**STOCKFISH, "CMakeLists.txt": "project(x)\n", ".gitignore": "*.o\n"}) as root:
            result = run_check(vcs_ignore, make_context(root))
        self.assertIn("build directory", result.message)


class MakeDirectoryTests(unittest.TestCase):
    def test_make_runs_in_its_c_or_directory_folder_from_where_the_command_runs(self) -> None:
        run = replace(command("make"), directory="a")
        self.assertEqual(_directory(run, {"--directory": "b"}), "a/b")
        self.assertEqual(_directory(run, {"-C": "c", "--directory": "b"}), "a/c")
        self.assertEqual(_directory(run, {}), "a")
        self.assertEqual(_directory(command("make"), {}), ".")


class PatternTests(unittest.TestCase):
    """make's `%` patterns: the stem the first `%` matches, and `patsubst`'s replacement."""

    def test_the_stem_the_first_percent_matches(self) -> None:
        self.assertEqual(
            (_stem("a.c", "%.c"), _stem(".c", "%.c"), _stem("axb%c", "a%b%c"), _stem("all", "all")), ("a", "", "x", "")
        )
        self.assertEqual((_stem("abc", "ab%bc"), _stem("a.h", "%.c"), _stem("all", "al")), (None, None, None))

    def test_patsubst_puts_the_stem_in_the_first_percent_of_the_replacement(self) -> None:
        self.assertEqual(_substituted("a.c", "%.c", "%.%o"), "a.%o")
        self.assertEqual(_substituted("a.c", "a.c", "%.o"), "%.o")  # a pattern without % replaces the word whole
        self.assertEqual(_substituted("b.h", "%.c", "%.o"), "b.h")

    def test_an_explicit_rule_before_a_pattern_rule_whose_stem_is_not_empty(self) -> None:
        explicit, pattern = Rule(), Rule()
        makefile = Makefile(rules={"all": explicit, "%.o": pattern})
        found = [_rule(makefile, target) for target in ("all", "a.o", ".o")]
        ids = [None if each is None else (id(each[0]), each[1]) for each in found]
        self.assertEqual(ids, [(id(explicit), ""), (id(pattern), "a"), None])


if __name__ == "__main__":
    unittest.main()
