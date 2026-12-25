"""Reading Autotools projects (upstream #470) without running them: compiler flags and the tests `make check` runs."""

from __future__ import annotations

import unittest
import uuid
from unittest import mock

from project_validator.build_systems.autotools import _make_check, configure, configure_syntax
from project_validator.build_systems.cmake.evaluation import TOO_COMPLEX
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.tests_run import tests_run
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Status
from project_validator.facts import Command, PartlyRead, Unknown, conditions
from project_validator.facts.build import Applies, CompilerOption
from project_validator.facts.conditions import ALWAYS, DIMENSIONS, both, negated, only, requiring
from project_validator.facts.structure import Unit
from project_validator.parsing import Span
from project_validator.runner import run_check
from project_validator.tools.toolchains import GCC_LIKE
from tests.support import command, github_job, make_context, temp_project

C = frozenset({"C"})
GCC = frozenset(GCC_LIKE)
NOT_GCC = frozenset(DIMENSIONS["compilers"]) - GCC_LIKE

# jqlang/jq's configure.ac and Makefile.am, cut to what they say about flags and tests.
JQ_CONFIGURE = """\
AC_INIT([jq], [1.8])
AM_INIT_AUTOMAKE([1.11.2 subdir-objects parallel-tests foreign -Wall])
AC_PROG_CC
m4_version_prereq([2.70], [], [AC_PROG_CC_STDC])
dnl Windows: AM_CFLAGS += -municode
AM_CONDITIONAL([WIN32], [test "x$have_shlwapi" = x1 && test ! "x$have_cygwin" = x1])
AM_CONDITIONAL([ENABLE_ASAN], [test "x$enable_asan" = xyes])
AC_CONFIG_FILES([Makefile])
AC_OUTPUT
"""
JQ_MAKEFILE_AM = """\
### C source files to be built and distributed.
AM_CFLAGS = -Wextra -Wall -Wno-unused-parameter -Wno-unused-function \\
            -Woverlength-strings -Wstrict-prototypes

if WIN32
AM_CFLAGS += -municode
endif

if ENABLE_ASAN
AM_CFLAGS += -fsanitize=address
endif

bin_PROGRAMS = jq
jq_SOURCES = src/main.c

### Tests (make check)

TESTS = tests/mantest tests/jqtest tests/shtest tests/utf8test tests/base64test tests/uritest
if !WIN32
TESTS += tests/optionaltest
endif

jq.1.prebuilt: $(srcdir)/docs/content/manual/manual.yml
\t$(AM_V_GEN) ( cd ${abs_srcdir}/docs && $(PIPENV) run python build_manpage.py ) > $@
"""
JQ = {
    "configure.ac": JQ_CONFIGURE,
    "Makefile.am": JQ_MAKEFILE_AM,
    "src/main.c": "int main(void) { return 0; }\n",
}
# tmux's configure.ac: an LTO probe that sets -Werror in CFLAGS for one compile check, then restores it.
TMUX_LTO = """\
AC_PROG_CC
lto=no
if test "x$enable_optimizations" = xyes &&
   test "x$GCC" = xyes; then
	lto_cflags="$CFLAGS"
	for lto_flag in -flto=auto -flto; do
		CFLAGS="$lto_flag -Werror $lto_cflags"
		AC_LINK_IFELSE([AC_LANG_PROGRAM([], [])], [lto=$lto_flag])
		test "x$lto" != xno && break
	done
	CFLAGS="$lto_cflags"
fi
AM_CONDITIONAL(IS_GCC, test "x$GCC" = xyes -a "x$enable_fuzzing" != xyes)
AM_CONDITIONAL(IS_DEBUG, test "x$enable_debug" = xyes)
"""
TMUX_MAKEFILE_AM = """\
if IS_GCC
AM_CFLAGS += -std=gnu99
if IS_DEBUG
AM_CFLAGS += -Wno-long-long -Wall -W -Wformat=2
endif
endif
"""

# Each kind of configure.ac branch: an option, case, AS_CASE, a pushed language, if/elif/else.
BRANCHES = """\
AC_ARG_ENABLE([werror], [AS_HELP_STRING([--enable-werror], [warnings are errors])], [werror=$enableval])
AC_ARG_WITH([zlib], [AS_HELP_STRING([--with-zlib])], [], [ZLIB_CFLAGS=-DNO_ZLIB])
case "$host_os" in
  *mingw*) CFLAGS="$CFLAGS -municode" ;;
  *) CFLAGS="$CFLAGS -pthread" ;;
esac
AS_CASE([$host], [*-darwin*], [CFLAGS="$CFLAGS -Wno-deprecated"], [CFLAGS="$CFLAGS -Wformat=2"])
AC_LANG_PUSH([C++])
AX_APPEND_COMPILE_FLAGS([-Wold-style-cast])
AC_LANG_POP
AC_LANG([C++])
AC_LANG_POP
AC_PROG_CXX
if test "x$werror" = xyes; then
  CFLAGS="$CFLAGS -Werror"
elif test "x$GCC" != xyes || test -n "$x"; then
  QUIET='$CFLAGS -w'
else
  :
fi
"""


def _facts(files: dict[str, str]) -> tuple[object, ...]:
    with temp_project(files) as root:
        return make_context(root).facts.all


def _options(found: tuple[object, ...]) -> list[tuple[str, str, str | None, Applies]]:
    return [
        (fact.option, fact.origin.path, fact.target, fact.applies) for fact in found if isinstance(fact, CompilerOption)
    ]


class ConfigureSyntaxTests(unittest.TestCase):
    def test_macro_calls_and_shell_statements(self) -> None:
        text = 'AC_INIT([jq], [1.8])\nAC_PROG_CC\ndnl a comment\nif test "x$GCC" = xyes; then CFLAGS="-Wall"; fi\n'
        source = configure_syntax.Source.of(text)
        parsed = configure_syntax.parse(source, 0, len(text))
        written = [node.name if isinstance(node, configure_syntax.Macro) else node.text for node in parsed.nodes]
        self.assertEqual(written, ["AC_INIT", "AC_PROG_CC", 'if test "x$GCC" = xyes', 'then CFLAGS="-Wall"', "fi"])
        [init] = [node for node in parsed.nodes if isinstance(node, configure_syntax.Macro) and node.name == "AC_INIT"]
        self.assertEqual([text[start:end] for start, end in init.arguments], ["jq", "1.8"])
        self.assertEqual(parsed.problems, [])

    def test_an_assignment_to_a_name_like_a_macro_is_an_assignment(self) -> None:
        text = 'test "x$SAVED_CFLAGS" = x && \\\n\tAM_CFLAGS="-g"\n'
        parsed = configure_syntax.parse(configure_syntax.Source.of(text), 0, len(text))
        written = [node.text if isinstance(node, configure_syntax.Statement) else node.name for node in parsed.nodes]
        self.assertEqual(written, ['test "x$SAVED_CFLAGS" = x &&  \tAM_CFLAGS="-g"'])

    def test_a_call_never_closed_is_a_problem(self) -> None:
        text = "AC_INIT([jq]\n"
        parsed = configure_syntax.parse(configure_syntax.Source.of(text), 0, len(text))
        self.assertEqual([problem.reason for problem in parsed.problems], ["a macro call is never closed"])


class ConfigureTests(unittest.TestCase):
    def _words(self, text: str, name: str) -> list[str]:
        return [item.text for item in configure.evaluate("configure.ac", text).variables.get(name) or ()]

    def test_flags_configure_ac_sets_are_options_of_their_language(self) -> None:
        files = {
            "configure.ac": 'AC_INIT([a],[1])\nCFLAGS="$CFLAGS -Wall"\nAC_OUTPUT\n',
            "Makefile.am": "bin_PROGRAMS = a\n",
        }
        with temp_project(files) as root:
            found = [
                (fact.option, fact.origin.path, fact.applies) for fact in make_context(root).facts.of(CompilerOption)
            ]
        self.assertEqual(found, [("-Wall", "configure.ac", Applies(languages=frozenset({"C"})))])

    def test_a_probe_that_restores_cflags_leaves_no_flag(self) -> None:
        """tmux's LTO probe sets `-Werror` for one compile check and restores CFLAGS: no -Werror is left."""
        found = configure.evaluate("configure.ac", TMUX_LTO)
        self.assertNotIn("-Werror", [item.text for item in found.variables.get("CFLAGS") or ()])

    def test_flags_set_for_a_gcc_like_compiler(self) -> None:
        text = 'if test "x$GCC" = xyes; then\n  CFLAGS="$CFLAGS -Wall -Werror"\nelse\n  CFLAGS="$CFLAGS /W4"\nfi\n'
        found = configure.evaluate("configure.ac", text)
        items = {item.text: item.when for item in found.variables.get("CFLAGS") or ()}
        self.assertEqual(set(items), {"$CFLAGS", "-Wall", "-Werror", "/W4"})
        self.assertEqual(items["-Werror"], only("compilers", GCC_LIKE))
        self.assertEqual(items["/W4"], negated(only("compilers", GCC_LIKE)))

    def test_flag_macros_add_where_the_compiler_accepts_the_flag(self) -> None:
        text = (
            'AX_CHECK_COMPILE_FLAG([-Wshadow], [CFLAGS="$CFLAGS -Wshadow"])\n'
            "AX_APPEND_COMPILE_FLAGS([-Wall -Wextra], [WARN_CFLAGS])\n"
            "AX_APPEND_FLAG([-Werror], [WARN_CFLAGS])\n"
            "AC_SUBST([WARN_CFLAGS])\n"
            'AS_IF([test "x$enable_werror" = xyes], [WERROR=-Werror], [WERROR=])\n'
        )
        found = configure.evaluate("configure.ac", text)
        cflags = {item.text: item.when for item in found.variables.get("CFLAGS") or ()}
        self.assertEqual(cflags["-Wshadow"], requiring("the compiler accepts -Wshadow"))
        warn = {item.text: item.when for item in found.variables.get("WARN_CFLAGS") or ()}
        self.assertEqual(warn["-Wextra"], requiring("the compiler accepts -Wextra"))
        self.assertEqual(warn["-Werror"], ALWAYS)
        self.assertEqual(found.substituted, {"WARN_CFLAGS"})
        self.assertEqual(self._words(text, "WERROR"), ["-Werror"])

    def test_conditionals_on_the_compiler_and_on_what_is_not_known(self) -> None:
        found = configure.evaluate("configure.ac", TMUX_LTO)
        gcc = only("compilers", GCC_LIKE)
        self.assertEqual(found.conditionals["IS_GCC"], both(gcc, requiring("IS_GCC")))
        self.assertEqual(found.conditionals["IS_DEBUG"], requiring("IS_DEBUG"))

    def test_case_branches_options_and_languages(self) -> None:
        text = BRANCHES
        found = configure.evaluate("configure.ac", text)
        cflags = {item.text: item.when for item in found.variables.get("CFLAGS") or ()}
        mingw = requiring('"$host_os" matches *mingw*')
        self.assertEqual(cflags["-municode"], mingw)
        self.assertEqual(cflags["-pthread"], negated(mingw))
        self.assertEqual(cflags["-Wno-deprecated"], requiring("$host matches *-darwin*"))
        self.assertEqual(cflags["-Werror"], requiring('"x$werror" = xyes'))
        self.assertEqual([item.text for item in found.variables.get("QUIET") or ()], ["$CFLAGS", "-w"])
        zlib = {item.text: item.when for item in found.variables.get("ZLIB_CFLAGS") or ()}
        self.assertEqual(zlib["-DNO_ZLIB"], negated(requiring("--with-zlib is given")))
        cxx = {item.text: item.when for item in found.variables.get("CXXFLAGS") or ()}
        self.assertEqual(cxx["-Wold-style-cast"], requiring("the compiler accepts -Wold-style-cast"))

    def test_macros_the_file_defines_run_where_they_are_called(self) -> None:
        text = """\
AC_DEFUN([MY_WARNINGS], [CFLAGS="$CFLAGS -Wall"])
AC_DEFUN([LOOP], [LOOP])
MY_WARNINGS
AC_CACHE_CHECK([for x], [my_cv_x], [CFLAGS="$CFLAGS -Wextra"])
if AC_TRY_COMMAND([true]); then CPPFLAGS="-DX"; fi
LOOP
"""
        found = configure.evaluate("configure.ac", text)
        cflags = {item.text: item.when for item in found.variables.get("CFLAGS") or ()}
        self.assertEqual(cflags["-Wall"], ALWAYS)
        self.assertEqual(cflags["-Wextra"], requiring("AC_CACHE_CHECK() runs its argument 3"))
        [define] = found.variables.get("CPPFLAGS") or ()
        self.assertEqual(define.when, requiring("the test at configure.ac:5"))
        reasons = {problem.reason for problem in found.problems}
        self.assertIn(f"macros the file defines call each other more than {configure.MOST_DEFINED_CALLS} deep", reasons)

    def test_comments_quotes_and_what_is_never_closed(self) -> None:
        text = "# CFLAGS=-Wcomment\nX=1 # a comment\nAC_MSG_NOTICE([CFLAGS=-Wmessage])\n[unclosed\n"
        found = configure.evaluate("configure.ac", text)
        self.assertEqual(found.variables.get("CFLAGS"), None)
        self.assertEqual([problem.reason for problem in found.problems], ["a [quote] is never closed"])


class ConfigureFormsTests(unittest.TestCase):
    """The other ways configure.ac writes the same branches and assignments."""

    @staticmethod
    def _when(text: str, name: str = "CFLAGS") -> dict[str, object]:
        return {item.text: item.when for item in configure.evaluate("configure.ac", text).variables.get(name) or ()}

    def test_a_shell_test_in_brackets_is_a_requirement_as_written(self) -> None:
        """At the top level m4 strips `[ ... ]` quotes, so `if [ "x$a" = xyes ]` tests what is inside."""
        when = self._when('if [ "x$enable_warnings" = xyes ]; then\n  CFLAGS="$CFLAGS -Wall"\nfi\n')
        self.assertEqual(when["-Wall"], requiring('"x$enable_warnings" = xyes'))

    def test_several_assignments_on_one_line_each_set_their_variable(self) -> None:
        text = 'CFLAGS="-O2 -g" LDFLAGS="-Wl,--as-needed"\n'
        self.assertEqual(
            (set(self._when(text)), set(self._when(text, "LDFLAGS"))), ({"-O2", "-g"}, {"-Wl,--as-needed"})
        )

    def test_a_case_pattern_on_a_line_of_its_own(self) -> None:
        text = 'case "$host_os" in\n  *mingw*)\n    CFLAGS="$CFLAGS -municode"\n    ;;\nesac\n'
        self.assertEqual(self._when(text)["-municode"], requiring('"$host_os" matches *mingw*'))

    def test_an_assignment_in_builds_that_cannot_be_sets_nothing(self) -> None:
        """A test that the compiler is not GCC-like, inside one that it is: no build reaches the assignment."""
        text = 'if test "x$GCC" = xyes; then\n  if test "x$GCC" != xyes; then\n    CFLAGS="$CFLAGS /W4"\n  fi\nfi\n'
        self.assertEqual(self._when(text), {})

    def test_as_if_and_as_case_without_their_last_branch(self) -> None:
        """AS_IF with no else, and AS_CASE with no default: the flag holds only where the test or pattern does."""
        text = (
            'AS_IF([test "x$enable_werror" = xyes], [CFLAGS="$CFLAGS -Werror"])\n'
            'AS_CASE([$host_os], [*mingw*], [CFLAGS="$CFLAGS -municode"])\n'
        )
        when = self._when(text)
        self.assertEqual(when["-Werror"], requiring('"x$enable_werror" = xyes'))
        self.assertEqual(when["-municode"], requiring("$host_os matches *mingw*"))

    def test_ac_subst_with_a_value_sets_the_variable(self) -> None:
        text = 'AC_SUBST([WARN_CFLAGS], ["-Wall -Wextra"])\n'
        found = configure.evaluate("configure.ac", text)
        self.assertEqual(
            (found.substituted, set(self._when(text, "WARN_CFLAGS"))), ({"WARN_CFLAGS"}, {"-Wall", "-Wextra"})
        )

    def test_unquoted_arguments_keep_their_parentheses(self) -> None:
        """An older configure.ac passes AS_IF its arguments unquoted: `$(uname -s)` stays within the first."""
        text = 'AS_IF(test "x$(uname -s)" = xDarwin, CFLAGS="$CFLAGS -mmacosx-version-min=10.9")\n'
        self.assertEqual(self._when(text)["-mmacosx-version-min=10.9"], requiring('"x$(uname -s)" = xDarwin'))

    def test_a_definition_without_a_body_and_an_else_or_fi_with_no_if(self) -> None:
        """`AC_DEFUN([NAME])` defines nothing, and a stray `else` or `fi` is skipped: what follows is still read."""
        text = 'AC_DEFUN([MY_NOTHING])\nMY_NOTHING\nelse\nfi\nCFLAGS="$CFLAGS -Wall"\n'
        found = configure.evaluate("configure.ac", text)
        self.assertEqual((self._when(text)["-Wall"], found.problems), (ALWAYS, []))

    def test_a_configure_too_complex_to_follow_is_noted(self) -> None:
        """Past the condition bound (lowered here), the reader notes where it could not follow.

        Conditions persist in the process, so each reading uses fresh names: the test holds when rerun (mutmut)."""
        for _ in range(2):
            text = BRANCHES.replace("host", f"too_complex_{uuid.uuid4().hex}_host")
            with mock.patch.object(conditions, "MOST_NODES", 5):
                found = configure.evaluate("configure.ac", text)
            self.assertIn(TOO_COMPLEX, [problem.reason for problem in found.problems])


class AutotoolsTests(unittest.TestCase):
    def test_automake_flags_hold_in_the_builds_its_conditionals_say(self) -> None:
        options = _options(_facts(JQ))
        self.assertIn(("-Wall", "Makefile.am", None, Applies(languages=C)), options)
        self.assertIn(("-municode", "Makefile.am", None, Applies(languages=C, requires=frozenset({"WIN32"}))), options)
        asan = Applies(languages=C, requires=frozenset({"ENABLE_ASAN"}))
        self.assertIn(("-fsanitize=address", "Makefile.am", None, asan), options)

    def test_nested_conditionals_and_the_compiler(self) -> None:
        options = _options(_facts({"configure.ac": TMUX_LTO, "Makefile.am": TMUX_MAKEFILE_AM, "a.c": ""}))
        debug = Applies(compilers=GCC, languages=C, requires=frozenset({"IS_GCC", "IS_DEBUG"}))
        self.assertIn(("-Wall", "Makefile.am", None, debug), options)
        self.assertNotIn("-Werror", [option for option, *_ in options])

    def test_flags_configure_substitutes_come_from_configure(self) -> None:
        files = {
            "configure.ac": "AC_PROG_CC\nAX_APPEND_FLAG([-Wconversion], [WARN_CFLAGS])\nAC_SUBST([WARN_CFLAGS])\n",
            "Makefile.am": "AM_CFLAGS = $(WARN_CFLAGS)\nbin_PROGRAMS = app\napp_CFLAGS = -Werror\n",
            "app.c": "",
        }
        options = _options(_facts(files))
        self.assertIn(("-Wconversion", "configure.ac", None, Applies(languages=C)), options)
        self.assertIn(("-Werror", "Makefile.am", "app", Applies(languages=C)), options)

    def test_autotools_is_the_c_build_system(self) -> None:
        with temp_project(JQ) as root:
            [unit] = make_context(root).facts.of(Unit)
        self.assertIn("Autotools", unit.build_systems)
        self.assertIn("C", unit.languages)

    def test_jqs_warning_flags_count(self) -> None:
        files = {**JQ, **github_job("ubuntu-latest", "autoreconf -i", "./configure", "make -j4", "make check")}
        with temp_project(files) as root:
            result = run_check(compiler_warnings, make_context(root))
        self.assertEqual(result.status, Status.WARN, result.details)
        self.assertIn("found -Wall -Wextra", " ".join(result.details))

    def test_werror_in_makefile_am_counts(self) -> None:
        files = {**JQ, "Makefile.am": "AM_CFLAGS = -Wall -Werror\n", **github_job("ubuntu-latest", "make check")}
        with temp_project(files) as root:
            result = run_check(warnings_as_errors, make_context(root))
        self.assertEqual(result.status, Status.PASS, result.details)

    def test_a_makefile_am_below_its_configure(self) -> None:
        files = {
            "configure.ac": "AC_PROG_CC\nAM_CONDITIONAL([DEBUG], [test x$debug = xyes])\nAC_SUBST([EXTRA])\n",
            "src/Makefile.am": (
                "if !DEBUG\nAM_CFLAGS = -O2\nelse\nAM_CFLAGS = -Wall $(EXTRA) $(UNSET)\nendif\nif DEBUG\n"
            ),
            "lib/Makefile.am": "AM_CFLAGS = -Wshadow\n",
            "src/a.c": "",
        }
        found = _facts(files)
        options = {(option, path): applies for option, path, _, applies in _options(found)}
        debug = Applies(languages=C, requires=frozenset({"DEBUG"}))
        self.assertEqual(options[("-Wall", "src/Makefile.am")], debug)
        self.assertEqual(options[("-Wshadow", "lib/Makefile.am")], Applies(languages=C))
        notes = [(fact.subject, fact.reason) for fact in found if isinstance(fact, PartlyRead)]
        self.assertIn(("the file src/Makefile.am", "1 conditional never closed with endif"), notes)

    def test_an_unclosed_conditional_is_noted_at_the_file_s_last_line(self) -> None:
        found = _facts({"Makefile.am": "AM_CFLAGS = -Wall\nif DEBUG\nAM_CFLAGS += -g\n", "a.c": ""})
        notes = [(fact.reason, fact.origin.span) for fact in found if isinstance(fact, PartlyRead)]
        self.assertEqual(notes, [("1 conditional never closed with endif", Span(3))])

    def test_an_option_is_placed_at_its_line_and_a_continued_one_where_its_line_starts(self) -> None:
        text = "# the flags\nAM_CFLAGS = -Wall \\\n    -Wextra\nAM_CFLAGS += -Wshadow\n"
        found = _facts({"Makefile.am": text, "a.c": ""})
        lines = [(fact.option, fact.origin.span) for fact in found if isinstance(fact, CompilerOption)]
        self.assertEqual(lines, [("-Wall", Span(2)), ("-Wextra", Span(2)), ("-Wshadow", Span(4))])

    def test_a_recipe_s_lines_are_not_read(self) -> None:
        text = "AM_CFLAGS = -Wall\ncheck-local:\n\tAM_CFLAGS = -Wrecipe\n"
        self.assertEqual([option for option, *_ in _options(_facts({"Makefile.am": text, "a.c": ""}))], ["-Wall"])

    def test_a_substituted_variable_starts_with_what_configure_gives_it(self) -> None:
        files = {
            "configure.ac": "AC_PROG_CC\nAX_APPEND_FLAG([-Wconversion], [WARN_CFLAGS])\nAC_SUBST([WARN_CFLAGS])\n",
            "Makefile.am": "WARN_CFLAGS += -Wextra\nAM_CFLAGS = $(WARN_CFLAGS)\n",
            "a.c": "",
        }
        options = [(option, path) for option, path, *_ in _options(_facts(files))]
        self.assertEqual(options, [("-Wconversion", "configure.ac"), ("-Wextra", "Makefile.am")])

    def test_a_variable_set_only_where_it_is_not_used_adds_nothing(self) -> None:
        """`DEBUG_CFLAGS` is set only `if DEBUG`, and used only `if !DEBUG`: there it expands to nothing."""
        files = {
            "configure.ac": "AC_PROG_CC\nAM_CONDITIONAL([DEBUG], [test x$debug = xyes])\n",
            "Makefile.am": "if DEBUG\nDEBUG_CFLAGS = -O0 -g\nendif\n"
            "if !DEBUG\nAM_CFLAGS = -O2 $(DEBUG_CFLAGS)\nendif\n",
            "a.c": "",
        }
        self.assertEqual([option for option, *_ in _options(_facts(files))], ["-O2"])

    def test_a_makefile_am_without_a_configure(self) -> None:
        options = _options(_facts({"Makefile.am": "AM_CFLAGS = -Wall $(WARN)\n", "a.c": ""}))
        self.assertEqual([option for option, *_ in options], ["-Wall"])


class MakeCheckTests(unittest.TestCase):
    def test_make_check_runs_the_tests_makefile_am_names(self) -> None:
        """jq: `TESTS = tests/mantest ...`, and CI runs `make check VERBOSE=yes` (upstream #470)."""
        files = {**JQ, **github_job("ubuntu-latest", "./configure", "make", "make check VERBOSE=yes")}
        with temp_project(files) as root:
            result = run_check(tests_run, make_context(root))
        self.assertEqual(result.status, Status.PASS, result.details)
        self.assertIn("run by make check", result.message)

    def test_tests_not_run_by_ci(self) -> None:
        files = {**JQ, **github_job("ubuntu-latest", "./configure", "make")}
        with temp_project(files) as root:
            result = run_check(tests_run, make_context(root))
        self.assertEqual(result.status, Status.FAIL, result.details)
        self.assertIn("but no CI configuration runs make check", result.message)

    def test_make_check_in_a_build_tree_outside_the_checkout(self) -> None:
        files = {**JQ, **github_job("ubuntu-latest", "mkdir build && cd build && ../configure && make distcheck")}
        with temp_project(files) as root:
            result = run_check(tests_run, make_context(root))
        self.assertEqual(result.status, Status.PASS, result.details)

    def test_make_check_elsewhere_in_the_checkout_runs_no_automake_tests(self) -> None:
        files = {**JQ, "regress/Makefile": "check:\n\t./run\n", "regress/x.c": ""}
        files.update(github_job("ubuntu-latest", "make -C regress check"))
        with temp_project(files) as root:
            result = run_check(tests_run, make_context(root))
        self.assertIn("but no CI configuration runs make check", result.message)

    def test_make_in_an_automake_directory_is_read_not_unknown(self) -> None:
        """No makefile is in the checkout; Automake's targets are known, and Makefile.am's own rules are read."""
        lines = ("make", "make check", "make jq.1.prebuilt", "make no-such-target")
        files = {**JQ, **github_job("ubuntu-latest", *lines)}
        with temp_project(files) as root:
            facts = make_context(root).facts
        unknowns = [(fact.subject, fact.reason) for fact in facts.of(Unknown)]
        reason = "no rule of the makefile (or of the makefiles it includes) builds it"
        self.assertEqual(unknowns, [("the make target no-such-target", reason)])
        recipes = [fact.argv[:2] for fact in facts.of(Command) if fact.via and fact.origin.path == "Makefile.am"]
        self.assertIn(("cd", "${abs_srcdir}/docs"), recipes)

    def test_both_branches_of_an_automake_conditional_may_run(self) -> None:
        """`if DEBUG` holds where configure says (#845): its recipe runs behind that, the `else` one behind its
        negation."""
        makefile_am = "if DEBUG\nlint:\n\techo debug\nelse\nlint:\n\techo plain\nendif\n"
        files = {"configure.ac": "AC_PROG_CC\nAM_CONDITIONAL([DEBUG], [test x$d = xyes])\n", "Makefile.am": makefile_am}
        files.update(github_job("ubuntu-latest", "./configure", "make lint"))
        with temp_project({**files, "a.c": ""}) as root:
            facts = make_context(root).facts
        echoed = sorted(fact.argv for fact in facts.of(Command) if fact.argv[:1] == ("echo",))
        self.assertEqual(echoed, [("echo", "debug"), ("echo", "plain")])

    def test_a_partly_read_configure_is_noted(self) -> None:
        files = {**JQ, "configure.ac": "AC_INIT([jq]\n"}
        notes = [(fact.subject, fact.reason) for fact in _facts(files) if isinstance(fact, PartlyRead)]
        self.assertIn(("the file configure.ac", "a macro call is never closed"), notes)


class MakeCheckWhereTests(unittest.TestCase):
    """`make check` runs the tests where a Makefile.am is, or in a build tree of a project whose top has one."""

    def test_where_a_makefile_am_is_or_a_build_tree_of_one_at_the_top(self) -> None:
        sub_only = {
            "configure.ac": "AC_INIT([a],[1])\n",
            "sub/Makefile.am": "TESTS = t\n",
            "CMakeLists.txt": "project(x)\n",
        }
        top = {"Makefile.am": "SUBDIRS = sub\n", "sub/Makefile.am": "TESTS = t\n", "src/a.c": ""}
        lines = ("make check", "make -C sub check", "make -C build check", "make -C src check", "make all")
        for files, expected in (
            (sub_only, [False, True, False, False, False]),
            (top, [True, True, True, False, False]),
        ):
            with self.subTest(files=sorted(files)), temp_project(files) as root:
                facts = make_context(root).facts
                self.assertEqual([_make_check(command(line), facts) is not None for line in lines], expected)


if __name__ == "__main__":
    unittest.main()
