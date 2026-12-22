"""The commands derived from a shell script's tree: what the line splitter got wrong, and the tree gets right."""

from __future__ import annotations

import re
import unittest

from project_validator.facts.failing import fails
from project_validator.facts.shell import (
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
from project_validator.facts.shell_syntax import parse
from project_validator.limits import SHELL_NESTING
from project_validator.parsing import Span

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
        self.assertEqual(_commands("f() make"), [ShellCommand(argv=("make",), env=(), line="f() make")])

    def test_an_appending_assignment_is_no_command(self) -> None:
        self.assertEqual(_argvs('archives+=("$a")\nX+=1 make\n'), [("make",)])

    def test_an_array_given_to_declare_is_one_argument(self) -> None:
        commands = _commands("declare -a V=(\n  '1.7'\n  $(ls)\n)\nlocal x=(a b)\n")
        self.assertEqual(
            [(command.argv, command.nested) for command in commands],
            [(("ls",), True), (("declare", "-a", "V=(1.7 $(ls))"), False), (("local", "x=(a b)"), False)],
        )
        self.assertFalse([found for found in split_script("declare -a V=(a b)") if isinstance(found, Unsplittable)])

    def test_a_function_definition_is_not_a_command_but_its_body_runs(self) -> None:
        self.assertEqual(_argvs("warn () {\n  echo x\n}\nf() { ls; }\n"), [("echo", "x"), ("ls",)])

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
        from project_validator.facts import Command, Origin, PartlyRead, Unknown
        from project_validator.facts.expansion import script_facts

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
        from project_validator.facts import Command, Origin, PartlyRead, Unknown
        from project_validator.facts.expansion import script_facts

        facts = list(script_facts("fi\ndone\n", job="test", origin=Origin(path="ci.sh")))
        self.assertFalse([fact for fact in facts if isinstance(fact, (Command, PartlyRead))])
        self.assertEqual(
            [(fact.subject, fact.reason) for fact in facts if isinstance(fact, Unknown)],
            [("the script", "nothing in it could be read: fi closes nothing at 1:1; done closes nothing at 2:1")],
        )


if __name__ == "__main__":
    unittest.main()
