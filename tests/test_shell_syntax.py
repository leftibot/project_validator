"""The syntax of shell scripts: text to a tree with positions, before any command is derived from it."""

from __future__ import annotations

import re
import unittest
from collections.abc import Callable

from emptyproof.facts.shell import POWERSHELL, ShellCommand, Unsplittable, split_script
from emptyproof.facts.shell_syntax import (
    Arithmetic,
    Case,
    Compounded,
    For,
    Function,
    Group,
    If,
    Item,
    Loop,
    Script,
    Simple,
    Subshell,
    Substitution,
    Test,
    Verbatim,
    _closing,
    _Parser,
    _WordReader,
    parse,
    words_in,
)
from emptyproof.limits import SHELL_COMPOUNDS, SHELL_NESTING, SHELL_QUOTING
from emptyproof.parsing import Span
from tests.support import calls

# Substitutions that end at their last character: what may come before it does not end them.
_ENDING_LAST = (
    "$(echo X)",
    "$(echo \\))",
    "$(echo 'x\\')",  # a backslash is literal in single quotes
    "$(echo $'\\n' 'x\\')",  # but escapes in $'...'
    "$(echo $'')",
    "$(a (b) c)",
    "$((1 + 2))",
    "$(cat <<EOF\nEOF\n)",
    "$(cat <<F\n)\nF\n)",
    "$(cat << EOF\n)\nEOF\n)",
    "$(cat <<-\tEOF\n\t)\n\tEOF\n)",
    "$(cat <<\\EOF\n)\nEOF\n)",
    '$(cat <<E"O"F\n)\nEOF\n)',
    "$(cat <<XEOF\n)\nXEOF\n)",
    "$(cat <<''\n)\n\n)",
)
# Where others end (None: not before the end of the text).
_ENDS = {
    "$(cat <<EOF )\nbody\nEOF\n)": 13,  # the body starts on the next line
    "$(echo $((1 << 2))\necho )\n2\n)": 25,  # a shift by a number opens no here-document
    "$(cat <<'EOF\n)": None,  # an unclosed quote opens none either
    "$(cat <<": None,
    "$(cat <<EOF": None,
    "$(cat <<\\": None,
}


def _items(script: Script) -> list[Item]:
    return list(script.items)


def _command(text: str) -> object:
    """The only command of `text`, unwrapped from its item, list and pipeline."""
    [item] = _items(parse(text))
    [pipeline] = item.list.pipelines
    [command] = pipeline.commands
    return command.command if isinstance(command, Compounded) else command


def _simple(item: Item) -> Simple:
    """The only simple command of `item`."""
    [pipeline] = item.list.pipelines
    [command] = pipeline.commands
    if not isinstance(command, Simple):
        raise AssertionError(f"not a simple command: {command}")
    return command


def _argv(command: object) -> tuple[str, ...]:
    if not isinstance(command, Simple):
        raise AssertionError(f"not a simple command: {command}")
    return tuple(word.value for word in command.words)


class CacheTests(unittest.TestCase):
    def test_a_script_is_parsed_once(self) -> None:
        """#977: a step's script is read for its commands, the variables it sets and the files it opens."""
        self.assertIs(parse("make test"), parse("make test"))
        self.assertIsNot(parse("make test"), parse("make test", dialect=POWERSHELL))


class ListTests(unittest.TestCase):
    def test_items_and_or_lists_and_pipelines(self) -> None:
        [first, second] = _items(parse("a && b || c; d | e |& f &"))
        self.assertEqual(first.list.operators, ("&&", "||"))
        self.assertEqual(first.terminator, ";")
        [pipeline] = second.list.pipelines
        self.assertEqual(pipeline.operators, ("|", "|&"))
        self.assertEqual(second.terminator, "&")

    def test_a_newline_after_an_operator_continues_the_list(self) -> None:
        [item] = _items(parse("a &&\n  b |\n  c"))
        self.assertEqual(len(item.list.pipelines), 2)
        self.assertEqual(len(item.list.pipelines[1].commands), 2)

    def test_a_leading_bang_negates_the_pipeline(self) -> None:
        [item] = _items(parse("! grep -q x f"))
        self.assertTrue(item.list.pipelines[0].negated)


class CompoundTests(unittest.TestCase):
    def test_compound_commands(self) -> None:
        for text, kind in (
            ("( a; b )", Subshell),
            ("{ a; b; }", Group),
            ("if a; then b; elif c; then d; else e; fi", If),
            ("while a; do b; done", Loop),
            ("until a; do b; done", Loop),
            ("for x in a b; do c; done", For),
            ("case $x in a|b) c;; *) d;; esac", Case),
            ("[[ -f x && $y == z ]]", Test),
            ("(( i++ ))", Arithmetic),
            ("f() { a; }", Function),
            ("function f { a; }", Function),
        ):
            with self.subTest(text=text):
                self.assertIsInstance(_command(text), kind)

    def test_an_if_keeps_its_branches(self) -> None:
        command = _command("if a; then b; elif c; then d; else e; fi")
        if not isinstance(command, If):
            self.fail(command)
        self.assertEqual([clause.keyword for clause in command.clauses], ["if", "elif"])
        self.assertIsNotNone(command.otherwise)

    def test_a_case_keeps_its_patterns(self) -> None:
        command = _command("case $x in\n  a|b) c;;\n  *) d;;\nesac")
        if not isinstance(command, Case):
            self.fail(command)
        self.assertEqual([[word.value for word in item.patterns] for item in command.items], [["a", "b"], ["*"]])

    def test_a_for_keeps_its_variable_and_words(self) -> None:
        command = _command("for f in a 'b c'; do echo $f; done")
        if not isinstance(command, For) or command.words is None:
            self.fail(command)
        self.assertEqual((command.variable, [word.value for word in command.words]), ("f", ["a", "b c"]))

    def test_a_redirection_after_a_compound_command_is_its(self) -> None:
        [item] = _items(parse("while read l; do echo $l; done < input"))
        command = item.list.pipelines[0].commands[0]
        if not isinstance(command, Compounded):
            self.fail(command)
        self.assertEqual([redirection.operator for redirection in command.redirections], ["<"])
        [item, _] = _items(parse("while a; do b; done 2>err\nls"))
        command = item.list.pipelines[0].commands[0]
        if not isinstance(command, Compounded):
            self.fail(command)
        found = [
            (redirection.operator, redirection.target and redirection.target.value)
            for redirection in command.redirections
        ]
        self.assertEqual(found, [(">", "err")])


class LenientTests(unittest.TestCase):
    """What CI writes is not always a whole script: unclosed commands end with it, stray closing words are skipped."""

    def test_an_unclosed_compound_command_ends_with_the_script(self) -> None:
        command = _command("while true; do\n  make")
        if not isinstance(command, Loop):
            self.fail(command)
        self.assertEqual(len(command.body.items), 1)

    def test_a_closing_word_that_closes_nothing_is_skipped(self) -> None:
        self.assertEqual(
            [_argv(item.list.pipelines[0].commands[0]) for item in _items(parse("fi\nmake\ndone"))], [("make",)]
        )

    def test_an_if_without_then_is_a_condition_on_its_own_line(self) -> None:
        script = parse('if "a" equ "b" call x.bat\nopam init || exit /b 1')
        first, second = _items(script)
        command = first.list.pipelines[0].commands[0]
        if not isinstance(command, Compounded) or not isinstance(command.command, If):
            self.fail(command)
        self.assertEqual(len(command.command.clauses[0].condition.items), 1)
        self.assertEqual(_argv(second.list.pipelines[0].commands[0]), ("opam", "init"))


class WordTests(unittest.TestCase):
    def test_quotes_and_escapes_are_removed(self) -> None:
        self.assertEqual(_argv(_command("""echo 'a b' "c \\"d\\"" e\\ f""")), ("echo", "a b", 'c "d"', "e f"))

    def test_in_double_quotes_a_backslash_escapes_dollar_backquote_quote_and_itself(self) -> None:
        """Other escapes keep their backslash (#832)."""
        line = 'echo "\\$HOME" "\\`date\\`" "a\\"b" "c\\\\d" "e\\nf" "\\X"'
        self.assertEqual(_argv(_command(line)), ("echo", "$HOME", "`date`", 'a"b', "c\\d", "e\\nf", "\\X"))

    def test_a_continuation_joins_lines_with_a_space_and_a_last_escape_is_its_character(self) -> None:
        """In double quotes too: the lines join with one space (`\\` then a newline, or CRLF), not nothing."""
        line = 'echo "a\\\nb" "c\\\r\nd" \\$'
        self.assertEqual(_argv(_command(line)), ("echo", "a b", "c d", "$"))
        self.assertEqual(_errors(line), [])

    def test_a_number_before_a_redirection_is_its_descriptor_not_a_word(self) -> None:
        command = _simple(_items(parse("cat 0<in.txt 2>err"))[0])
        targets = [redirection.target.value for redirection in command.redirections if redirection.target]
        self.assertEqual((_argv(command), targets), (("cat",), ["in.txt", "err"]))

    def test_a_redirection_takes_a_number_as_its_target_and_may_have_none(self) -> None:
        """`>2>err` writes the file `2`; a `>` at the end has no target."""
        for line, found in (("make >2>err", [(">", "2"), (">", "err")]), ("make >", [(">", None)])):
            with self.subTest(line=line):
                command = _simple(_items(parse(line))[0])
                redirections = [(found.operator, found.target and found.target.value) for found in command.redirections]
                self.assertEqual((_argv(command), redirections), (("make",), found))

    def test_ansi_c_quoting_escapes_its_quote(self) -> None:
        self.assertEqual(_argv(_command("grep -- $'a\\'b' f")), ("grep", "--", "a'b", "f"))

    def test_substitutions_are_parsed_in_turn(self) -> None:
        command = _command('echo "$(git rev-parse HEAD)" `date` <(curl x)')
        if not isinstance(command, Simple):
            self.fail(command)
        substitutions = [part for word in command.words for part in word.substitutions()]
        self.assertEqual([part.written for part in substitutions], ["$(git rev-parse HEAD)", "`date`", "<(curl x)"])
        self.assertTrue(all(isinstance(part, Substitution) and part.script.items for part in substitutions))

    def test_a_here_document_in_a_substitution_is_read_as_one(self) -> None:
        """Its body is data, even with a quote or a parenthesis the substitution would otherwise end at (#680,
        cmake_template's template-janitor.yml)."""
        cases = {
            "an unbalanced quote": "$(cat <<'EOF'\nit's \"unbalanced (\nEOF\n)",
            "a parenthesis in the delimiter": "$(cat <<'a(b'\nbody\na(b\n)",
            "indented with <<-": "$(cat <<-EOF\n\tx)\n\tEOF\n)",
        }
        for name, substitution in cases.items():
            with self.subTest(case=name):
                script = parse(f'X="{substitution}"\necho done')
                self.assertEqual(script.errors, ())
                [first, second] = _items(script)
                [assignment] = _simple(first).assignments
                [part] = assignment.value.substitutions()
                self.assertEqual(part.written, substitution)
                [inner] = _items(part.script)
                self.assertEqual(_argv(_simple(inner)), ("cat",))
                self.assertEqual(_argv(_simple(second)), ("echo", "done"))

    def test_only_the_end_word_alone_ends_a_here_document_and_only_tabs_after_a_dash(self) -> None:
        """`<<-` strips leading tabs; an end word with blanks around it is a line of the body (#826)."""
        scripts = (
            "cat <<EOF\n  EOF\nmake test\nEOF\necho done",
            "cat <<EOF\nEOF \nmake test\nEOF\necho done",
            "cat <<-EOF\n\tmake test\n\t\tEOF\necho done",
            "cat <<-EOF\n  EOF\nmake test\nEOF\necho done",
            "cat <<EOF\n\tEOF\nmake test\nEOF\necho done",
        )
        for script in scripts:
            with self.subTest(script=script):
                self.assertEqual(_all_argvs(script), [("cat",), ("echo", "done")])

    def test_a_substitution_ends_after_the_end_word_alone(self) -> None:
        script = "echo $(cat <<EOF\n  EOF\n)\nEOF\n) done"
        self.assertEqual(_all_argvs(script), [("cat",), ("echo", "$(cat <<EOF\n  EOF\n)\nEOF\n)", "done")])

    def test_a_here_document_never_closed_runs_to_the_end(self) -> None:
        for script in ("cat <<EOF\nmake\n", "cat <<EOF\nmake"):
            with self.subTest(script=script):
                self.assertEqual(_all_argvs(script), [("cat",)])

    def test_a_here_string_or_a_shift_opens_no_here_document(self) -> None:
        """`<<<` and `<<` in arithmetic take no body: the lines after them are still read."""
        for script in ("X=$(tr a b <<<'x'\necho y\n)", "X=$((a << b\n+ 1))", "X=$(tr a b <<< x\necho y\n)"):
            with self.subTest(script=script):
                parsed = parse(script)
                self.assertEqual(parsed.errors, ())
                [item] = _items(parsed)
                [assignment] = _simple(item).assignments
                [_, part] = assignment.value.parts
                self.assertIsInstance(part, Substitution | Verbatim)
                self.assertEqual(getattr(part, "written", None), script.removeprefix("X="))

    def test_a_substitution_ends_at_its_own_closing_parenthesis(self) -> None:
        """Not at one quoted, escaped, nested or in a here-document body, however the delimiter is written."""
        for text, end in {**{text: len(text) for text in _ENDING_LAST}, **_ENDS}.items():
            with self.subTest(text=text):
                self.assertEqual(_closing(text, 0, len(text), "\\"), end)
        before = "x\nEOF\n"
        text = f"{before}$(cat <<EOF\nbody\nEOF\n)"
        self.assertEqual(_closing(text, len(before), len(text), "\\"), len(text))

    def test_arithmetic_and_opaque_text_are_kept_as_written(self) -> None:
        script = parse("echo $((1 + 2)) ${{ a == 'b' }}", opaque=re.compile(r"\$\{\{.*?\}\}"))
        [item] = _items(script)
        command = item.list.pipelines[0].commands[0]
        if not isinstance(command, Simple):
            self.fail(command)
        self.assertEqual([type(word.parts[0]) for word in command.words[1:]], [Verbatim, Verbatim])
        self.assertEqual(_argv(command), ("echo", "$((1 + 2))", "${{ a == 'b' }}"))

    def test_assignments_and_redirections_are_not_words(self) -> None:
        command = _command("CC=gcc A+=x arr=(a b) make 2>&1 >log <<EOF\nbody\nEOF")
        if not isinstance(command, Simple):
            self.fail(command)
        self.assertEqual([assignment.name for assignment in command.assignments], ["CC", "A", "arr"])
        self.assertEqual(_argv(command), ("make",))
        self.assertEqual([redirection.operator for redirection in command.redirections], [">&", ">", "<<"])
        self.assertEqual(
            [redirection.target and redirection.target.value for redirection in command.redirections],
            ["1", "log", "EOF"],
        )

    def test_every_word_of_a_command_in_order(self) -> None:
        """Assignments' values and elements, words, redirection targets (#856)."""
        command = _command("A=$x arr=(a b) make all >log <<EOF\nbody\nEOF")
        if not isinstance(command, Simple):
            self.fail(command)
        values = [word.value for word in words_in(command)]
        self.assertEqual(values, ["A=$x", "arr=", "a", "b", "make", "all", "log", "EOF"])

    def test_a_quoted_operator_is_a_word(self) -> None:
        self.assertEqual(_argv(_command("cat a '>' b \\; c")), ("cat", "a", ">", "b", ";", "c"))


class PositionTests(unittest.TestCase):
    def test_nodes_say_where_they_are(self) -> None:
        script = parse("echo a\n  make all")
        _, second = _items(script)
        command = second.list.pipelines[0].commands[0]
        if not isinstance(command, Simple):
            self.fail(command)
        self.assertEqual(command.span, Span(2, 3, 2, 11))
        self.assertEqual(command.words[1].span, Span(2, 8, 2, 11))

    def test_logical_lines_join_continuations_and_skip_comments(self) -> None:
        text = "a \\\n  b\n# only a comment\n\nc # trailing\n"
        script = parse(text)
        self.assertEqual([text[start:end] for start, end in script.lines], ["a \\\n  b", "c # trailing"])


def _errors(text: str) -> list[tuple[str, int, int | None]]:
    """The syntax errors of `text`: each reason with its line and column."""
    return [(error.message, error.line or 0, error.column) for error in parse(text).errors]


def _argvs(text: str) -> list[tuple[str, ...]]:
    """The argv of every simple command at the top of `text`, in order."""
    return [
        tuple(word.value for word in command.words)
        for item in _items(parse(text))
        for pipeline in item.list.pipelines
        for command in pipeline.commands
        if isinstance(command, Simple)
    ]


def _growth(owner: type, name: str, script: Callable[[int], str]) -> float:
    """How many times more `owner.name` runs reading `script(8)` than `script(4)`: 2 if linear, 4 if quadratic, 16 or
    more if the work doubles at each level."""
    return calls(owner, name, lambda: parse(script(8))) / calls(owner, name, lambda: parse(script(4)))


def _repeated(unit: str) -> Callable[[int], str]:
    """A script of `unit` that many times, then a command."""
    return lambda times: unit * times + "\nmake"


def _all_argvs(text: str) -> list[tuple[str, ...]]:
    """The argv of every command `split_script` derives from `text`, nested ones too, in its order."""
    return [tuple(found.argv) for found in split_script(text) if isinstance(found, ShellCommand)]


class RecoveryTests(unittest.TestCase):
    """A script with an error reports it, with where it is, and keeps everything that can still be read."""

    def test_a_well_formed_script_has_no_errors(self) -> None:
        script = 'set -e\nif [ -f x ]; then\n  make || exit 1\nfi\ncase $1 in a) b;; esac\necho "$(date)" ${X:-y}\n'
        self.assertEqual(_errors(script), [])

    def test_an_unclosed_quote_ends_with_its_line(self) -> None:
        text = 'make\necho "open\nls'
        self.assertEqual(_argvs(text), [("make",), ("echo", "open"), ("ls",)])
        self.assertEqual(_errors(text), [("No closing quotation", 2, 6)])

    def test_an_unclosed_single_quote_and_parameter_expansion_end_with_their_line(self) -> None:
        text = "echo 'a b\necho ${X:-c\nls"
        self.assertEqual(_argvs(text), [("echo", "a b"), ("echo", "${X:-c"), ("ls",)])
        self.assertEqual(_errors(text), [("No closing quotation", 1, 6), ("No closing brace", 2, 6)])

    def test_an_unclosed_substitution_is_text(self) -> None:
        self.assertEqual(_argvs("echo $(ls\nmake"), [("echo", "$(ls"), ("make",)])
        self.assertEqual(_errors("echo $(ls\nmake"), [("the command substitution is never closed", 1, 6)])
        self.assertEqual(_errors("echo `ls"), [("the command substitution is never closed", 1, 6)])

    def test_a_trailing_escape_is_text(self) -> None:
        self.assertEqual(_argvs("echo a\\"), [("echo", "a\\")])
        self.assertEqual(_errors("echo a\\"), [("No escaped character", 1, 7)])

    def test_substitutions_nest_at_most_the_limit_deep(self) -> None:
        most = SHELL_NESTING.most
        self.assertEqual(_errors("echo " + "$(" * most + "x" + ")" * most), [])
        deeper = "echo " + "$(" * (most + 1) + "x" + ")" * (most + 1)
        script = parse(f"make\n{deeper}\nls")
        self.assertEqual(_argvs(f"make\n{deeper}\nls"), [("make",), ("echo", deeper[5:]), ("ls",)])
        self.assertEqual(script.errors, ())
        innermost = Script((script.items[1],), (), 0, 0)
        for _ in range(most):
            [item] = _items(innermost)
            command = item.list.pipelines[0].commands[0]
            if not isinstance(command, Simple):
                self.fail(command)
            [substitution] = list(command.words[-1].substitutions())
            innermost = substitution.script
        self.assertEqual([error.message for error in innermost.errors], [SHELL_NESTING.reason])

    def test_compound_commands_nest_at_most_the_limit_deep(self) -> None:
        most = SHELL_COMPOUNDS.most
        self.assertEqual(_errors("{ " * most + "make" + "; }" * most), [])
        self.assertEqual(_all_argvs("{ " * most + "make" + "; }" * most), [("make",)])
        deeper = "{ " * (most + 1) + "make" + "; }" * (most + 1)
        # Past the limit the commands are still read, flat, and the limit is reported once, where it was reached.
        self.assertEqual(_errors(deeper), [(SHELL_COMPOUNDS.reason, 1, 2 * most + 1)])
        self.assertEqual(_all_argvs(f"{deeper}\nls"), [("make",), ("ls",)])

    def test_a_for_whose_arithmetic_is_cut_short_is_read(self) -> None:
        """A `for (` cut short at the end of a script is read, without taking a second parenthesis that is not there."""
        for text in ("for (", "for ((", "for ( a"):
            with self.subTest(text=text):
                self.assertEqual(_all_argvs(text), [])

    def test_case_items_read_flat_past_the_limit_end(self) -> None:
        """Past the limit, a pattern's `)` ends the command it follows; the case item holding it still moves on."""
        most = SHELL_COMPOUNDS.most
        text = "case a in a) " * (most + 1) + "make" + ";; esac" * (most + 1)
        self.assertIn(("make",), _all_argvs(text))

    def test_no_nesting_exhausts_the_stack(self) -> None:
        """Every opener nested far past the limit, and the deepest substitutions full of compound commands, are read
        without a RecursionError."""
        far = 2000
        for opener, closer in (
            ("{ ", "; }"),
            ("( ", " )"),
            ("if a; then ", "; fi"),
            ("while a; do ", "; done"),
            ("case a in a) ", ";; esac"),
            ("if|", ""),
        ):
            with self.subTest(opener=opener):
                self.assertIn(("make",), _all_argvs(opener * far + "make" + closer * far))
        # Definitions nothing calls run nothing (#804).
        self.assertEqual(_all_argvs("f() { " * far + "make" + "; }" * far), [])
        compounds = "{ " * SHELL_COMPOUNDS.most + "make" + "; }" * SHELL_COMPOUNDS.most
        self.assertIn(("make",), _all_argvs("echo " + "$(" * SHELL_NESTING.most + compounds + ")" * SHELL_NESTING.most))

    def test_no_chain_of_calls_exhausts_the_stack(self) -> None:
        """Each call walks a body inside the caller's (#804): past `SHELL_COMPOUNDS` levels a call stays a command,
        and the limit is reported."""

        def chain(length: int) -> str:
            return (
                "".join(f"f{index}() {{ f{index + 1}; }}\n" for index in range(length))
                + f"f{length}() {{ make; }}\nf0\n"
            )

        self.assertIn(("make",), _all_argvs(chain(SHELL_COMPOUNDS.most - 1)))
        found = list(split_script(chain(2000)))
        # The call one level too deep stays a command, reported where it is.
        most = SHELL_COMPOUNDS.most
        self.assertEqual([tuple(one.argv) for one in found if isinstance(one, ShellCommand)], [(f"f{most}",)])
        caller = f"f{most - 1}() {{ "
        deepest = Unsplittable(
            line=f"{caller}f{most}; }}", reason=SHELL_COMPOUNDS.reason, span=Span(most, len(caller) + 1)
        )
        self.assertEqual([one for one in found if isinstance(one, Unsplittable)], [deepest])

    def test_only_a_posix_script_defines_functions(self) -> None:
        script = "f() { make; }\nf\n"
        self.assertEqual(_all_argvs(script), [("make",)])
        powershell = [
            tuple(one.argv) for one in split_script(script, dialect=POWERSHELL) if isinstance(one, ShellCommand)
        ]
        self.assertEqual(powershell, [("f",), ("make",), ("f",)])

    def test_a_call_in_a_substitution_is_as_deep_as_the_command_around_it(self) -> None:
        """A substitution's commands know the functions running and the depth where it is written (#804)."""
        found = list(split_script("f() { echo $(f); }\nf\n"))
        self.assertEqual(
            [tuple(one.argv) for one in found if isinstance(one, ShellCommand)], [("f",), ("echo", "$(f)")]
        )
        self.assertEqual(len(found), 2)
        most = SHELL_COMPOUNDS.most
        chain = "".join(f"f{index}() {{ echo $(f{index + 1}); }}\n" for index in range(200)) + "f0\n"
        found = list(split_script(chain))
        commands = [tuple(one.argv) for one in found if isinstance(one, ShellCommand)]
        self.assertEqual(commands[:2], [(f"f{most}",), ("echo", f"$(f{most})")])
        self.assertEqual(len(commands), most + 1)
        self.assertEqual([one.reason for one in found if isinstance(one, Unsplittable)], [SHELL_COMPOUNDS.reason])

    def test_a_line_that_is_only_an_error_takes_no_status_from_the_next(self) -> None:
        """The call too deep is reported on its caller's line, which runs nothing; the next line reads `$?`."""
        chain = "".join(f"f{index}() {{ f{index + 1}; echo $?; }}\n" for index in range(200)) + "f0\n"
        found = list(split_script(chain))
        self.assertEqual([one.reason for one in found if isinstance(one, Unsplittable)], [SHELL_COMPOUNDS.reason])
        self.assertEqual(_all_argvs(chain)[0], (f"f{SHELL_COMPOUNDS.most}",))

    def test_no_nesting_of_quotes_and_parameter_expansions_exhausts_the_stack(self) -> None:
        """`${` and quotes nested far past the limit, closed or not, on one or many lines, are read without a
        RecursionError (found by fuzzing)."""
        far = 2000
        for text in ("${a" * far + "}" * far, '"${' * far, "${a\n" * far, '"$(' * far):
            with self.subTest(text=text[:6]):
                self.assertIn(("make",), _all_argvs(text + "\nmake"))
        quotes = '"${a' * SHELL_QUOTING.most + '}"' * SHELL_QUOTING.most
        deepest = "echo " + "$(" * SHELL_NESTING.most + "echo " + quotes + ")" * SHELL_NESTING.most
        self.assertIn(("make",), _all_argvs(deepest + "\nmake"))
        self.assertIn(SHELL_QUOTING.reason, [message for message, _, _ in _errors("${a" * far)])

    def test_unclosed_compound_commands_say_so(self) -> None:
        for text, error in (
            ("if a; then\n  b", ("the if is never closed with fi", 1, 1)),
            ("while true; do\n  make", ("the while is never closed with done", 1, 1)),
            ("for f in a b; do\n  echo", ("the for is never closed with done", 1, 1)),
            ("case $x in\n a) b;;", ("the case is never closed with esac", 1, 1)),
            ("make && { a; b", ("the { is never closed with }", 1, 9)),
            ("( cd x && make", ("the ( is never closed with )", 1, 1)),
            ("[[ -f x", ("the [[ is never closed with ]]", 1, 1)),
        ):
            with self.subTest(text=text):
                self.assertEqual(_errors(text), [error])

    def test_a_condition_without_its_body_says_so(self) -> None:
        self.assertEqual(_errors('if "a" equ "b" call x.bat\nmake'), [("the if has no then", 1, 1)])
        self.assertEqual(_errors("while read x\nmake"), [("the while has no do", 1, 1)])

    def test_each_condition_without_its_body_is_reported_once(self) -> None:
        self.assertEqual(_errors("if|if|x"), [("the if has no then", 1, 1), ("the if has no then", 1, 4)])
        self.assertEqual(_errors("while if x\nmake"), [("the while has no do", 1, 1), ("the if has no then", 1, 7)])

    def test_conditions_without_their_bodies_nest_without_rereading_the_script(self) -> None:
        # Each `if` looks for its `then` to the end of the script once; nesting them must not multiply that search, so
        # the bodies read grow with the conditions, not with 2 to the power of them.
        self.assertLess(
            _growth(_Parser, "body", lambda depth: "if|" * depth + "x\n" + "while if|" * (depth // 2) + "x"), 3
        )
        self.assertEqual(len(parse("if|" * 25 + "x\n" + "while if|" * 12 + "x").errors), 49)

    def test_unclosed_quotes_and_expansions_nest_without_rereading_their_line(self) -> None:
        # An unclosed `${` or quote is read again to the end of its line; one inside it, already read to that end,
        # must not read itself again, which doubled the work at each level (found by fuzzing).
        for unit, errors in (("${", 30), ('"${', 31), ('${"', 31)):  # the quotes after the first are inside it
            with self.subTest(unit=unit):
                self.assertLess(_growth(_WordReader, "bounded", _repeated(unit)), 5)
                self.assertEqual(len(parse(unit * 30 + "\nmake").errors), errors)
                self.assertEqual(_argvs(unit * 30 + "\nmake")[-1], ("make",))

    def test_unclosed_expansions_on_lines_of_their_own_are_each_read_to_the_end_once(self) -> None:
        # An unclosed `${` is first read to the end of the script, through each later one; each of those, once found
        # unclosed, must not be read to the end again, which doubled the work per line (found by fuzzing).
        for unit, errors in (("${a\n", 1), ('"\n${a', 2)):  # an unclosed quote, then the `${` after it
            with self.subTest(unit=unit):
                self.assertLess(_growth(_WordReader, "bounded", _repeated(unit)), 5)
                self.assertEqual(len(parse(unit * 30 + "\nmake").errors), errors * 30)
                self.assertEqual(_argvs(unit * 30 + "\nmake")[-1], ("make",))

    def test_what_closes_nothing_says_so(self) -> None:
        self.assertEqual(_argvs("fi\nmake\ndone"), [("make",)])
        self.assertEqual(_errors("fi\nmake\ndone"), [("fi closes nothing", 1, 1), ("done closes nothing", 3, 1)])
        self.assertEqual(_errors("make )"), [(") closes nothing", 1, 6)])

    def test_powershell_has_no_compound_commands_to_be_wrong_about(self) -> None:
        self.assertEqual([error.message for error in parse("if ($x) { a }", dialect=POWERSHELL).errors], [])


if __name__ == "__main__":
    unittest.main()
