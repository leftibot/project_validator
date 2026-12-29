"""The commands derived from a shell script's tree: what the line splitter got wrong, and the tree gets right."""

from __future__ import annotations

import re
import unittest

from emptyproof.facts.failing import fails
from emptyproof.facts.shell import (
    CMD,
    POWERSHELL,
    ShellCommand,
    Unsplittable,
    file_operands,
    guard_of,
    set_words,
    split_script,
    written_paths,
)
from emptyproof.facts.shell_syntax import parse
from emptyproof.limits import SHELL_CALLS, SHELL_NESTING
from emptyproof.parsing import Span

MAKE_VARIABLE = re.compile(r"\$(?:\([^()]*\)|\{[^{}]*\}|[^({$\s])")


def _commands(script: str, opaque: re.Pattern[str] | None = None) -> list[ShellCommand]:
    return [found for found in split_script(script, opaque) if isinstance(found, ShellCommand)]


def _argvs(script: str) -> list[tuple[str, ...]]:
    return [command.argv for command in _commands(script)]


def _powershell_argvs(script: str) -> list[tuple[str, ...]]:
    """The words of each command a PowerShell script runs."""
    return [command.argv for command in split_script(script, dialect=POWERSHELL) if isinstance(command, ShellCommand)]


class SharedReadingTests(unittest.TestCase):
    """What exit_status, shell_values and tools read from the same commands (#856)."""

    def test_what_can_only_fail(self) -> None:
        for words, alone, after in (
            (("false",), True, True),
            (("exit", "1"), True, True),
            (("exit", "0"), False, False),
            (("exit",), False, True),
            (("exit", "$code"), False, True),
            (("return", "2"), False, True),
            (("return",), False, True),
            (("false", "x"), True, True),
            (("make",), False, False),
        ):
            with self.subTest(words=words):
                self.assertEqual((fails(words), fails(words, after_failure=True)), (alone, after))

    def test_a_bracket_test_needs_both_brackets(self) -> None:
        guard = guard_of(parse("[ -f x ]"))
        self.assertEqual(guard and guard[:2], (("-f", "x"), True))
        self.assertIsNone(guard_of(parse("[ -f x")))

    def test_set_s_options_and_whether_it_replaces_the_arguments(self) -> None:
        on = [(True, "errexit"), (True, "nounset"), (True, "pipefail")]
        self.assertEqual(set_words(["-euo", "pipefail"]), (on, False))
        self.assertEqual(set_words(["-oe", "pipefail"]), ([(True, "pipefail"), (True, "errexit")], False))
        self.assertEqual(set_words(["+e", "--posix"]), ([(False, "errexit")], False))
        self.assertEqual(set_words(["--"]), ([], True))
        self.assertEqual(set_words(["-x", "a"]), ([(True, "xtrace")], True))
        self.assertEqual(set_words(["-"]), ([], False))
        self.assertEqual(set_words(["-", "a"]), ([], True))
        self.assertEqual(set_words(["+"]), ([], False))
        # Not an option: ends them; unknown long options are skipped; `-o` at the end names nothing; unknown letters
        # stand for themselves.
        for words, found in (
            (["ab"], ([], True)),
            (["Xe"], ([], True)),
            (["--frob", "-e"], ([(True, "errexit")], False)),
            (["-o"], ([(True, "")], False)),
            (["-q"], ([(True, "q")], False)),
        ):
            with self.subTest(words=words):
                self.assertEqual(set_words(words), found)

    def test_the_files_a_line_writes(self) -> None:
        self.assertEqual(written_paths("make > build.log 2>&1 && cmd | tee -a out.txt"), ("build.log", "out.txt"))
        self.assertEqual(written_paths("touch x y; cat < in; echo 'a > b' &>> log"), ("x", "y", "log"))
        self.assertEqual(written_paths("make"), ())
        # A compound command's redirection is written by each command in it.
        self.assertEqual(written_paths("{ echo a; echo b; } > g; (cd x && make) >> h"), ("g", "g", "h", "h"))
        self.assertEqual(written_paths("if a; then b; fi > i 2> e"), ("i", "e", "i", "e"))
        self.assertEqual(written_paths("while read x; do echo; done < in > out"), ("out", "out"))
        self.assertEqual(written_paths("{ { echo a; } > i; } > o"), ("i", "o"))

    def test_the_files_a_writer_s_operands_name(self) -> None:
        self.assertEqual(file_operands(("tee", "-a", "out", "more")), ("out", "more"))
        self.assertEqual(file_operands(("touch", "x")), ("x",))
        self.assertEqual(file_operands(("sudo", "tee", "x")), ())
        self.assertEqual(file_operands(()), ())


class StructureTests(unittest.TestCase):
    def test_case_patterns_are_not_commands(self) -> None:
        script = 'case "$x" in\n  OWNER|MEMBER)\n    echo ok\n    ;;\n  *)\n    echo no\n    ;;\nesac\n'
        self.assertEqual(_argvs(script), [("echo", "ok"), ("echo", "no")])

    def test_an_array_over_several_lines_is_an_assignment(self) -> None:
        script = 'args=(\n  --dist out\n  --title "$V"\n)\npython build.py "${args[@]}"\n'
        self.assertEqual(_argvs(script), [("python", "build.py", "${args[@]}")])

    def test_a_function_s_body_may_be_one_plain_command(self) -> None:
        self.assertEqual(_commands("f() make\nf"), [ShellCommand(argv=("make",), env=(), line="f() make", ends=True)])

    def test_an_appending_assignment_is_no_command(self) -> None:
        self.assertEqual(_argvs('archives+=("$a")\nX+=1 make\n'), [("make",)])

    def test_an_array_given_to_declare_is_one_argument(self) -> None:
        commands = _commands("declare -a V=(\n  '1.7'\n  $(ls)\n)\nlocal x=(a b)\n")
        self.assertEqual(
            [(command.argv, command.nested) for command in commands],
            [(("ls",), True), (("declare", "-a", "V=(1.7 $(ls))"), False), (("local", "x=(a b)"), False)],
        )
        self.assertFalse([found for found in split_script("declare -a V=(a b)") if isinstance(found, Unsplittable)])

    def test_a_function_runs_its_body_where_it_is_called_and_never_where_it_is_defined(self) -> None:
        """Upstream #804: a definition runs nothing; each call runs the body, in the call's place."""
        self.assertEqual(_argvs("warn () {\n  echo x\n}\nf() { ls; }\n"), [])
        self.assertEqual(_argvs("f() { ls; }\necho a\nf\nf\n"), [("echo", "a"), ("ls",), ("ls",)])
        self.assertEqual(_argvs("f() { g; }\ng() { ls; }\nf\n"), [("ls",)])

    def test_a_function_s_body_has_its_call_s_arguments(self) -> None:
        """`$1` to `$9`, `$@` and `$*` in the body are the call's words; the script's own stay as written."""
        self.assertEqual(_argvs('t() { pytest "$1"; }\nt tests\n'), [("pytest", "tests")])
        self.assertEqual(_argvs('run() { "$@"; }\nrun pytest -q\n'), [("pytest", "-q")])
        script = 't() { echo "${1}x$3" "${@}" "all: $*"; }\nt a b\n'
        self.assertEqual(_argvs(script), [("echo", "ax", "a", "b", "all: a b")])
        self.assertEqual(_argvs('t() { echo "$10" $2; }\nt a\n'), [("echo", "a0", "")])
        self.assertEqual(_argvs('echo "$1" "$@"\n'), [("echo", "$1", "$@")])
        self.assertEqual(_argvs('t() { echo "a$@" "${*}b"; }\nt x y\n'), [("echo", "ax y", "x yb")])

    def test_a_substitution_in_a_body_has_the_call_s_arguments(self) -> None:
        found = _argvs('t() { x=$(ls "$1"); echo $(id "$@"); }\nt a\n')
        self.assertEqual(sorted(found), [("echo", '$(id "a")'), ("id", "a"), ("ls", "a")])

    def test_what_follows_a_call_in_a_body_is_still_listed_at_the_outer_call(self) -> None:
        script = "g() { :; }\nf() { g; echo $(ls); }\nid\n\nf\n"
        self.assertEqual(_argvs(script), [("id",), ("ls",), (":",), ("echo", "$(ls)")])

    def test_a_quoted_or_escaped_dollar_in_a_body_is_no_argument(self) -> None:
        script = "p() { awk '{print $1}' \\$2 \"$2\"; }\np a b\n"
        self.assertEqual(_argvs(script), [("awk", "{print $1}", "$2", "b")])

    def test_an_argument_naming_a_function_calls_it(self) -> None:
        self.assertEqual(_argvs('run() { "$@"; }\nchk() { ls "$1"; }\nrun chk src\n'), [("ls", "src")])
        script = 'f() { g "$1"; }\ng() { ls "$1" "$2"; }\nf a\nls "$1"\n'
        self.assertEqual(_argvs(script), [("ls", "a", ""), ("ls", "$1")])

    def test_a_function_named_but_not_called_is_read_where_it_is_defined(self) -> None:
        """What may call it is not followed (`time`, `eval`, `trap`, `export -f`, a loop over names): its body counts
        as run, in the definition's place."""
        for caller in ("time chk", "eval chk", "trap chk EXIT", "export -f chk", "for t in chk; do :; done"):
            found = _commands("chk() { ls; }\n" + caller + "\n")
            self.assertEqual(found[0].argv, ("ls",), caller)
            self.assertEqual((found[0].span or Span(0)).line, 1, caller)
        for script in ("f() { ls; }\ntrap f EXIT\n", "f() ls\ntrap f EXIT\n", "f() (ls)\ntrap f EXIT\n"):
            body, trap = _commands(script)
            self.assertEqual((body.operator.strip(";"), body.condition, body.ends), ("", "", False), script)
            self.assertEqual((trap.argv[0], trap.ends), ("trap", True), script)
        script = "a() { ls; }\nb() { id; }\na\ntrap b EXIT\n"
        self.assertEqual(_argvs(script), [("id",), ("ls",), ("trap", "b", "EXIT")])
        self.assertEqual(_argvs("chk() { ls; }\necho chks\n"), [("echo", "chks")])

    def test_a_command_named_at_run_time_may_call_any_function_not_called(self) -> None:
        """`"$@"`, `$1`, `"cmd_$1"`: every function nothing calls is read where it is defined."""
        defined = "build() { make; }\ntest() { pytest; }\n"
        for caller in ('"$@"', "$1", '"cmd_$1"', 'for t in a b; do "$t"; done'):
            self.assertEqual(_argvs(defined + caller + "\n")[:2], [("make",), ("pytest",)], caller)
        self.assertEqual(_argvs(defined + 'build\n"$@"\n'), [("pytest",), ("make",), ("$@",)])
        self.assertEqual(_argvs(defined + 'echo "$1"\n'), [("echo", "$1")])

    def test_a_function_read_where_defined_does_not_call_itself(self) -> None:
        self.assertEqual(_argvs("f() { ls; f; }\ntrap f EXIT\n"), [("ls",), ("f",), ("trap", "f", "EXIT")])

    def test_an_argument_takes_its_default_when_the_call_gives_none(self) -> None:
        """`${1:-tests}` and `${1-tests}`; an empty argument takes the default of `:-` only."""
        script = 't() { pytest "${1:-tests}" "${2-x}" "${3:-}"; }' + "\nt\nt a b\nt '' ''\n"
        expected = [("pytest", "tests", "x", ""), ("pytest", "a", "b", ""), ("pytest", "tests", "", "")]
        self.assertEqual(_argvs(script), expected)
        self.assertEqual(_argvs('t() { pytest "${1:-a-b}" "${2-c-d}"; }\nt\n'), [("pytest", "a-b", "c-d")])

    def test_a_shift_in_a_body_drops_the_call_s_first_arguments(self) -> None:
        script = 'group() { echo "$1"; shift; "$@"; }\ngroup Tests pytest -q\n'
        self.assertEqual(_argvs(script), [("echo", "Tests"), ("shift",), ("pytest", "-q")])
        script = 'run() { shift 2; echo "$1" "$@"; shift x; echo "$1"; shift 9; echo "$@"; }\nrun a b c d\nshift\n'
        expected = [("shift", "2"), ("echo", "c", "c", "d"), ("shift", "x"), ("echo", "d"), ("shift", "9"), ("echo",)]
        self.assertEqual(_argvs(script), [*expected, ("shift",)])

    def test_calls_are_followed_up_to_a_budget_for_the_script(self) -> None:
        """Each of 20 functions calls the next twice: a million calls, were all followed. Past `SHELL_CALLS` a call
        stays a command, and the limit is noted once."""
        doubling = "".join(f"f{index}() {{ f{index + 1}; f{index + 1}; }}\n" for index in range(20))
        found = list(split_script(doubling + "f20() { make; }\nf0\n"))
        reasons = [one.reason for one in found if isinstance(one, Unsplittable)]
        self.assertEqual(reasons, [f"its function calls are followed {SHELL_CALLS} times at most"])
        argvs = [one.argv for one in found if isinstance(one, ShellCommand)]
        self.assertLess(len(argvs), 2 * SHELL_CALLS)
        self.assertIn(("f20",), argvs)
        # A substitution's calls count too, and a script within the budget is followed whole.
        nested = "".join(f"g{index}() {{ echo $(g{index + 1}) $(g{index + 1}); }}\n" for index in range(20))
        self.assertLess(len(list(split_script(nested + "g20() { make; }\ng0\n"))), 4 * SHELL_CALLS)
        within = "f() { make; }\n" + "f\n" * SHELL_CALLS
        self.assertEqual(_argvs(within), [("make",)] * SHELL_CALLS)
        past = [one for one in split_script(within + "  f\n") if isinstance(one, Unsplittable)]
        self.assertEqual([(one.line, one.span) for one in past], [("f", Span(SHELL_CALLS + 2, 3))])
        self.assertEqual(_argvs(within + "f\n")[-1], ("f",))

    def test_a_function_calling_itself_runs_its_body_once(self) -> None:
        self.assertEqual(_argvs("f() { ls; f; }\nf\n"), [("ls",), ("f",)])

    def test_a_call_before_the_definition_is_a_command(self) -> None:
        """The shell defines a function when it reaches the definition."""
        self.assertEqual(_argvs("f\nf() { ls; }\n"), [("f",)])

    def test_a_function_called_in_a_substitution_runs_there(self) -> None:
        self.assertEqual(_argvs("f() { ls; }\nout=$(f)\n"), [("ls",)])
        self.assertEqual([command.nested for command in _commands("f() { ls; }\necho $(f)\n")], [True, False])

    def test_an_arithmetic_command_runs_nothing(self) -> None:
        self.assertEqual(_argvs("(( i++ ))\nif (( $A < $B )); then exit 1; fi\n"), [("exit", "1")])

    def test_a_condition_over_several_lines_is_one_condition(self) -> None:
        script = 'if [ -n "$A" ] ||\n   ! git merge-base --is-ancestor a b; then\n  exit 1\nfi\n'
        conditions = [command.condition for command in _commands(script)]
        self.assertEqual(conditions, ["if", "if", ""])

    def test_a_negated_group_negates_every_command_in_it(self) -> None:
        commands = _commands("! (report | tee summary | grep ':x:')")
        self.assertEqual([command.condition for command in commands], ["!", "!", "!"])


class WordTests(unittest.TestCase):
    def test_an_apostrophe_in_a_comment_does_not_quote_what_follows(self) -> None:
        script = '# Extract the binary\'s paths\nTARGET=$(dirname "$LIB")\n'
        self.assertEqual(
            [(command.argv, command.env, command.nested) for command in _commands(script)],
            [(("dirname", "$LIB"), (), False)],
        )

    def test_a_quoted_parenthesis_does_not_close_a_substitution(self) -> None:
        script = "opens=$(grep -cE '(open|openat)\\([^)]*\"x\"' log || true)\necho \"$(printf ')')\"\n"
        self.assertEqual(
            [command.argv for command in _commands(script)],
            [("grep", "-cE", '(open|openat)\\([^)]*"x"', "log"), ("true",), ("printf", ")"), ("echo", "$(printf ')')")],
        )

    def test_a_parameter_expansion_is_one_word_and_runs_its_substitutions(self) -> None:
        commands = _commands('make -j ${JOBS:-$(nproc)} ${MSG:-"a b"} ${X:-a b}\n')
        self.assertEqual(
            [(command.argv, command.nested) for command in commands],
            [(("nproc",), True), (("make", "-j", "${JOBS:-$(nproc)}", "${MSG:-a b}", "${X:-a b}"), False)],
        )

    def test_escapes_in_a_quoted_parameter_expansion_are_kept(self) -> None:
        self.assertEqual(_argvs('echo "${tag//-/\\~}" ${tag//-/\\~}\n'), [("echo", "${tag//-/\\~}", "${tag//-/~}")])

    def test_an_ansi_c_quote_inside_a_substitution_does_not_unbalance_it(self) -> None:
        commands = _commands("x=$(rg -o $'[\\'`]' f | sort)\n")
        self.assertEqual([(command.argv[0], command.nested) for command in commands], [("rg", True), ("sort", False)])

    def test_a_number_before_a_spaced_redirection_is_an_argument(self) -> None:
        self.assertEqual(_argvs("report -p 0 >> summary\n"), [("report", "-p", "0")])

    def test_a_process_substitution_runs_its_command(self) -> None:
        commands = _commands("bash <(curl https://x/install.sh)\n")
        self.assertEqual(
            [(command.argv, command.nested) for command in commands],
            [(("curl", "https://x/install.sh"), True), (("bash", "<(curl https://x/install.sh)"), False)],
        )

    def test_a_fallback_names_opaque_text_as_written(self) -> None:
        [first, _] = _commands("test -f a || $(call GET,x)\n", MAKE_VARIABLE)
        self.assertEqual(first.fallback, "$(call GET,x)")


class PowerShellTests(unittest.TestCase):
    def test_an_assignment_is_no_command_but_a_command_it_assigns_runs(self) -> None:
        script = '$workspace = "C:\\" + (Split-Path $env:X -Leaf)\n$n = 3\n$r = gh issue create -t x\n$a += "b"\n'
        found = [found.argv for found in split_script(script, dialect=POWERSHELL) if isinstance(found, ShellCommand)]
        self.assertEqual(found, [("gh", "issue", "create", "-t", "x")])

    def test_each_block_s_commands_run_after_its_header(self) -> None:
        """`if ($x) { make }` runs make, its body; a loop's header runs nothing (#828)."""
        scripts = {
            "if ($x) { make }": [("$x",), ("make",)],
            "if (Test-Path x) { make test; ctest } else { ninja }": [
                ("Test-Path", "x"),
                ("make", "test"),
                ("ctest",),
                ("ninja",),
            ],
            "if ($x) {\n  make\n} elseif ($y) {\n  ninja\n}": [("$x",), ("make",), ("$y",), ("ninja",)],
            "foreach ($f in $files) { lint $f }": [("lint", "$f")],
            "try { make } catch { exit 1 } finally { clean }": [("make",), ("exit", "1"), ("clean",)],
            "do { make } while ($x)": [("make",), ("$x",)],
        }
        for script, expected in scripts.items():
            with self.subTest(script=script):
                self.assertEqual(_powershell_argvs(script), expected)

    def test_keywords_in_any_case_and_headers_and_labels_that_run_nothing(self) -> None:
        """Definitions' and blocks' headers run nothing; nor do a switch's labels (#828)."""
        scripts = {
            "If ($x) { make } ElseIf ($y) { ninja }": [("$x",), ("make",), ("$y",), ("ninja",)],
            "If($x) { make }": [("$x",), ("make",)],
            "ForEach ($f in $files) { lint $f }": [("lint", "$f")],
            "function Build { make }\nFilter F { ninja }": [("make",), ("ninja",)],
            "param($a)\nbegin { a } process { b } end { c }": [("a",), ("b",), ("c",)],
            "class C { }\nmake": [("make",)],
            "switch ($x) { 'a' { make } default { ninja } }": [("make",), ("ninja",)],
            "Switch -Regex ($x) {\n  'a' { make }\n  default {\n    ninja\n  }\n}\nctest": [
                ("make",),
                ("ninja",),
                ("ctest",),
            ],
        }
        for script, expected in scripts.items():
            with self.subTest(script=script):
                self.assertEqual(_powershell_argvs(script), expected)

    def test_a_command_after_a_block_is_no_condition(self) -> None:
        """Nor is one after an empty block (`{}`), which runs nothing (#828)."""
        for script in ("while ($x) {}; make", "if ($x) { }; make", "if ($x) { a }; make"):
            with self.subTest(script=script):
                found = [found for found in split_script(script, dialect=POWERSHELL) if isinstance(found, ShellCommand)]
                self.assertEqual([(command.argv, command.condition) for command in found][-1], (("make",), ""))
                self.assertNotIn(("$x", "{}"), [command.argv for command in found])

    def test_a_block_s_parts_keep_their_place_and_what_they_read(self) -> None:
        """Each part's span is its own; the first keeps the assignments, the last the redirections (#828)."""
        found = list(split_script("X=1 make { a > $(Get-Name) }\nif ($x) {\n  ninja\n}", dialect=POWERSHELL))
        commands = {command.argv[0]: command for command in found if isinstance(command, ShellCommand)}
        self.assertEqual(commands["make"].env, (("X", "1"),))
        self.assertEqual(commands["a"].env, ())
        self.assertTrue(commands["Get-Name"].nested)
        self.assertEqual(commands["ninja"].span, Span(3, 3, 3, 8))
        line = [
            (command.argv[0], command.span)
            for command in found
            if isinstance(command, ShellCommand) and command.span is not None and command.span.line == 1
        ]
        # The redirection's substitution runs once, before the line's commands.
        expected = [("Get-Name", Span(1, 18, 1, 26)), ("make", Span(1, 5, 1, 9)), ("a", Span(1, 12, 1, 13))]
        self.assertEqual(line, expected)

    def test_the_operator_after_a_block_is_its_last_command_s(self) -> None:
        """`if ($x) { make } || echo skipped`: make's failure is what `||` catches, not the test's (#828)."""
        found = split_script("if ($x) { make } || echo skipped\nif ($y)\n{\n  ninja\n}", dialect=POWERSHELL)
        commands = [(found.argv, found.operator, found.fallback) for found in found if isinstance(found, ShellCommand)]
        expected = [("$x",), "", ""], [("make",), "||", "echo skipped"], [("echo", "skipped"), "", ""]
        self.assertEqual(commands[:3], [tuple(row) for row in expected])
        self.assertEqual(commands[3:], [(("$y",), "", ""), (("ninja",), "", "")])

    def test_what_is_piped_into_a_block_reaches_each_part(self) -> None:
        found = split_script("Get-ChildItem | ForEach-Object { make }", dialect=POWERSHELL)
        piped = [(command.argv, command.piped) for command in found if isinstance(command, ShellCommand)]
        into = (("Get-ChildItem",),)
        self.assertEqual(piped, [(("Get-ChildItem",), ()), (("ForEach-Object",), into), (("make",), into)])

    def test_a_block_s_body_is_no_condition(self) -> None:
        found = [
            found for found in split_script("if ($x) { make }", dialect=POWERSHELL) if isinstance(found, ShellCommand)
        ]
        self.assertEqual([(command.argv, command.condition) for command in found], [(("$x",), "if"), (("make",), "")])


class CmdTests(unittest.TestCase):
    """Windows cmd, as GitHub's `shell: cmd` and batch files run scripts."""

    @staticmethod
    def _split(script: str) -> list[tuple[str, ...]]:
        return [found.argv for found in split_script(script, dialect=CMD) if isinstance(found, ShellCommand)]

    def test_a_backslash_is_a_path_separator_and_the_caret_escapes_and_continues(self) -> None:
        script = "build\\Release\\app.exe --x ^\n  --y\necho a^&b\n"
        self.assertEqual(self._split(script), [("build\\Release\\app.exe", "--x", "--y"), ("echo", "a&b")])

    def test_double_quotes_quote_and_keep_carets_but_single_quotes_and_dollars_are_text(self) -> None:
        script = 'cmake -G "NMake Makefiles" "-DX=a^b" ..\necho \'a b\' $HOME #1\n'
        self.assertEqual(
            self._split(script),
            [("cmake", "-G", "NMake Makefiles", "-DX=a^b", ".."), ("echo", "'a", "b'", "$HOME", "#1")],
        )

    def test_rem_and_double_colons_start_comments_only_where_a_command_starts(self) -> None:
        self.assertEqual(self._split("REM build it\n:: and test it\nrem\necho rem ::\n"), [("echo", "rem", "::")])

    def test_operators_separate_commands(self) -> None:
        script = "cmake --build . && ctest || exit /b 1 & echo done ; x\n"
        self.assertEqual(
            self._split(script),
            [("cmake", "--build", "."), ("ctest",), ("exit", "/b", "1"), ("echo", "done", ";", "x")],
        )

    def test_an_if_or_for_runs_its_command_and_a_block_holds_commands(self) -> None:
        script = (
            "@echo off\n"
            "if errorlevel 1 exit /b 1\n"
            'if not exist "build" (\n  mkdir build\n) else (\n  echo ok\n)\n'
            'if /i "%CC%"=="cl" call vcvars.bat x64\n'
            "if %A% EQU 1 (ctest) else (ctest -V)\n"
            "for %%f in (*.c) do cl /c %%f\n"
            "%ProgramFiles(x86)%\\tool.exe /x\n"
            "call :label\n"
            ":label\n"
        )
        self.assertEqual(
            self._split(script),
            [
                ("echo", "off"),
                ("exit", "/b", "1"),
                ("mkdir", "build"),
                ("echo", "ok"),
                ("vcvars.bat", "x64"),
                ("ctest",),
                ("ctest", "-V"),
                ("cl", "/c", "%%f"),
                ("%ProgramFiles(x86)%\\tool.exe", "/x"),
            ],
        )


class ErrorTests(unittest.TestCase):
    """A script with an error yields the error, its place, and every command still readable."""

    def _stream(self, script: str) -> list[object]:
        return [
            found.argv if isinstance(found, ShellCommand) else (found.reason, found.line, found.span)
            for found in split_script(script)
        ]

    def test_an_unclosed_quote_is_reported_and_the_rest_is_read(self) -> None:
        self.assertEqual(
            self._stream('make\necho "open\nls\n'),
            [("make",), ("No closing quotation", 'echo "open', Span(2, 6)), ("echo", "open"), ("ls",)],
        )

    def test_an_unclosed_compound_command_is_reported_and_its_commands_are_read(self) -> None:
        self.assertEqual(
            self._stream("if [ -f x ]; then\n  make\n"),
            [("the if is never closed with fi", "if [ -f x ]; then", Span(1, 1)), ("[", "-f", "x", "]"), ("make",)],
        )

    def test_a_line_nested_too_deeply_keeps_its_command(self) -> None:
        deep = "echo " + "$(" * 60 + "x" + ")" * 60
        found = list(split_script(f"cmake --build build\nctest\n{deep}\n"))
        top = [item.argv for item in found if isinstance(item, ShellCommand) and not item.nested]
        self.assertEqual(top, [("cmake", "--build", "build"), ("ctest",), ("echo", deep[5:])])
        self.assertIn(SHELL_NESTING.reason, [item.reason for item in found if isinstance(item, Unsplittable)])


class PartlyReadTests(unittest.TestCase):
    """What the parser cannot follow is noted, never unknown, and what it read is used."""

    def test_a_script_read_in_part_is_noted_not_unknown(self) -> None:
        from emptyproof.facts import Command, Origin, PartlyRead, Unknown
        from emptyproof.facts.expansion import script_facts

        origin = Origin(path=".github/workflows/ci.yml", at=("jobs", "test", "steps", 0, "run"))
        facts = list(script_facts('make\necho "open\nctest\n', job="test", origin=origin))
        self.assertEqual(
            [fact.argv for fact in facts if isinstance(fact, Command)], [("make",), ("echo", "open"), ("ctest",)]
        )
        self.assertFalse([fact for fact in facts if isinstance(fact, Unknown)])
        [noted] = [fact for fact in facts if isinstance(fact, PartlyRead)]
        self.assertEqual((noted.subject, noted.reason), ("the command 'echo \"open'", "No closing quotation at 2:6"))

    def test_a_script_nothing_can_be_read_from_is_unknown(self) -> None:
        """When the parser learns nothing from a script, what it runs is unknown."""
        from emptyproof.facts import Command, Origin, PartlyRead, Unknown
        from emptyproof.facts.expansion import script_facts

        facts = list(script_facts("fi\ndone\n", job="test", origin=Origin(path="ci.sh")))
        self.assertFalse([fact for fact in facts if isinstance(fact, (Command, PartlyRead))])
        self.assertEqual(
            [(fact.subject, fact.reason) for fact in facts if isinstance(fact, Unknown)],
            [("the script", "nothing in it could be read: fi closes nothing at 1:1; done closes nothing at 2:1")],
        )


if __name__ == "__main__":
    unittest.main()
