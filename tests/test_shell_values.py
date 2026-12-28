"""The values a shell script's variables may hold at each command, from every assignment that reaches it (#482)."""

from __future__ import annotations

import unittest

from project_validator import policy_tables
from project_validator.facts import shell_values
from project_validator.facts.shell_values import assigned, opens_files, values_at

# Argument sets a function body is followed with (policy/limits.toml).
CALLS = policy_tables.load("limits")["shell"]["function_calls"]


def _at(script: str, name: str, *, line: int = -1, given: dict[str, str] | None = None) -> object:
    """What `name` holds at the command on `line` (the last command's, by default)."""
    found = values_at(script, given or {})
    spans = sorted(found, key=lambda span: (span.line, span.column or 0))
    span = spans[-1] if line < 0 else next(span for span in spans if span.line == line)
    return found[span].get(name, "not set")


class ShellValuesTests(unittest.TestCase):
    def test_every_path_to_a_command_gives_its_values(self) -> None:
        cases = {
            "if a; then X=1; elif b; then X=2; else exit 1; fi\nrun $X": frozenset({"1", "2"}),
            "if a; then X=1; else X=2; fi\nrun $X": frozenset({"1", "2"}),
            "X=1\nX=2\nrun $X": frozenset({"2"}),
            'case $1 in a) X=1;; b) X=2;; *) X=3;; esac\nrun "$X"': frozenset({"1", "2", "3"}),
            "X=a\nY=${X}b\nrun $Y": frozenset({"ab"}),
            "export X=1 Y\nrun $X": frozenset({"1"}),
            "X=1\n(X=2)\nrun $X": frozenset({"1"}),
            "X=1\nX=2 | cat\nrun $X": frozenset({"1"}),
            "X=1\nprintf '%s' -v X\nrun $X": frozenset({"1"}),  # `-v` sets a variable only as the first option
            "X=1\nprintf '%s' X\nrun $X": frozenset({"1"}),
            "X=1\ngetopts ab Y X\nrun $X": frozenset({"1"}),  # `X` is an argument getopts parses
            "X=1\ntrue && X=2\nrun $X": frozenset({"1", "2"}),
            "X=1\nfalse || exit 1\nrun $X": frozenset({"1"}),
            "X=1\n{ X=2; }\nrun $X": frozenset({"2"}),
        }
        for script, expected in cases.items():
            with self.subTest(script=script):
                self.assertEqual(_at(script, "X" if "Y=$" not in script else "Y"), expected)

    def test_a_value_not_all_of_whose_assignments_are_known_is_not_known(self) -> None:
        for script in (
            "if a; then X=1; fi\nrun $X",
            "X=$(date)\nrun $X",
            "X='$Y'\nrun $X",
            "X=1\nread X\nrun $X",
            'X=1\neval "$CMD"\nrun $X',
            "X=1\n. ./env.sh\nrun $X",
            "X=1\nwhile a; do X=$X.; done\nrun $X",
            "for X in a $Y; do :; done\nrun $X",
            "for X; do :; done\nrun $X",
            "X=1\n((X++))\nrun $X",
            "X=1\nlet X=2\nrun $X",
            "X=1\n: ${X:=2}\nrun $X",
            "X=1\nunset X\nrun $X",
            "X=1\nprintf -v X '%s' 2\nrun $X",
            "X=1\ngetopts ab X\nrun $X",
            "declare -a X=(1 2)\nrun $X",
            "X=(1 2)\nrun $X",
            "X=$1\nrun $X",
        ):
            with self.subTest(script=script):
                self.assertNotIsInstance(_at(script, "X"), frozenset)

    def test_a_lookup_of_a_program_stands_for_it(self) -> None:
        """policy/command_lines.toml's program_lookups (libgit2's `CTEST=$(which ctest)`); nothing else is read."""
        for script in (
            "X=$(which ctest)\nrun $X",
            "X=`command -v ctest`\nrun $X",
            'X="$(type -P ctest)"\nrun $X',
            # Declared, quoted, or with its errors sent elsewhere (#824).
            "export X=$(which ctest)\nrun $X",
            "declare X=$(command -v ctest)\nrun $X",
            "readonly X=$(which ctest)\nrun $X",
            'X=$(which "ctest")\nrun $X',
            "X=$(which ctest 2>/dev/null)\nrun $X",
        ):
            with self.subTest(script=script):
                self.assertEqual(_at(script, "X"), frozenset({"ctest"}))
        for script in (
            "X=$(which $T)\nrun $X",
            "X=$(which ctest)/bin\nrun $X",
            "X=$(which -a ctest)\nrun $X",
            "X=$(which ctest; echo)\nrun $X",
            "X=$(which ctest | head -1)\nrun $X",
        ):
            with self.subTest(script=script):
                self.assertNotIsInstance(_at(script, "X"), frozenset)

    def test_an_eval_of_one_assignment_sets_only_that_variable(self) -> None:
        """libgit2's `should_run`, called with more arguments than are followed: its eval sets only `skip`."""
        calls = "".join(f"should_run {name}\n" for name in ("A", "B", "C", "D", "E", "F", "G", "H"))
        script = f'X=1\nshould_run() {{ eval "skip=\\${{SKIP_${{1}}}}"; }}\n{calls}run $X'
        self.assertEqual(_at(script, "X"), frozenset({"1"}))
        self.assertNotIsInstance(_at('X=1\neval "$1=2"\nrun $X', "X"), frozenset)

    def test_a_value_the_script_is_given_holds_until_it_is_set(self) -> None:
        self.assertEqual(_at("run $X", "X", given={"X": "a"}), frozenset({"a"}))
        self.assertEqual(_at("if b; then X=c; fi\nrun $X", "X", given={"X": "a"}), frozenset({"a", "c"}))
        self.assertIsNone(_at("eval x\nrun $X", "X", given={"X": "a"}))

    def test_a_for_loop_s_variable_is_one_of_its_words(self) -> None:
        """Upstream #945: in the loop's body."""
        cases = {
            'for X in a "b c"; do\n  run $X\ndone': frozenset({"a", "b c"}),
            "for X in src/*.py; do\n  run $X\ndone": frozenset({"src/*.py"}),
            "Y=b\nfor X in a $Y; do\n  run $X\ndone": frozenset({"a", "b"}),
            # A value word splitting would split is not one word.
            'Y="a b"\nfor X in $Y; do\n  run $X\ndone': None,
            "for X in $(ls); do\n  run $X\ndone": None,
            # A single-quoted word's `$` is text, not followed.
            "Y=b\nfor X in '$Y'; do\n  run $X\ndone": None,
        }
        for script, expected in cases.items():
            with self.subTest(script=script):
                self.assertEqual(_at(script, "X", line=script.count("\n")), expected)

    def test_a_for_loop_s_words_count_up_to_the_most_values(self) -> None:
        most = shell_values.MOST_VALUES
        for count, expected in ((most, frozenset(map(str, range(most)))), (most + 1, None)):
            with self.subTest(count=count):
                words = " ".join(map(str, range(count)))
                self.assertEqual(_at(f"for X in {words}; do\n  run $X\ndone", "X", line=2), expected)

    def test_a_while_loop_s_condition_runs_before_its_body(self) -> None:
        self.assertEqual(_at("X=1\nwhile X=2 && true; do\n  run $X\ndone", "X", line=3), frozenset({"2"}))

    def test_a_loop_that_sets_the_same_value_again_keeps_it(self) -> None:
        self.assertEqual(_at("X=1\nwhile a; do X=2; done\nrun $X", "X"), frozenset({"1", "2"}))

    def test_a_function_runs_with_the_values_where_it_is_called(self) -> None:
        script = "f() {\n  local X=inner\n  run $Y\n  return 0\n}\nY=a\nf\nY=b\nf\nrun $X $Y\n"
        self.assertEqual(_at(script, "Y", line=3), frozenset({"a", "b"}))
        self.assertEqual(_at(script, "X"), "not set")
        self.assertNotIn(4, {span.line for span in values_at("g() {\n  run\n}\n", {})})

    def test_a_function_that_calls_itself_is_not_followed_again(self) -> None:
        self.assertNotIsInstance(_at("f() { X=1; f; }\nf\nrun $X", "X"), frozenset)

    def test_a_function_is_followed_with_a_few_sets_of_values_then_what_it_sets_is_not_known(self) -> None:
        """A function body is followed once per set of values, a few at most (nvm.sh)."""
        calls = "".join(f"Y={index}\nf\n" for index in range(CALLS + 1))
        script = f"f() {{\n  X=1\n}}\n{calls}run $X\n"
        self.assertIsNone(_at(script, "X"))
        self.assertEqual(_at(f"f() {{\n  X=1\n}}\nf\nf\n{calls[:4]}run $X\n", "X"), frozenset({"1"}))
        self.assertNotIsInstance(_at(f"f() {{\n  eval x\n}}\n{calls}run $X\n", "X"), frozenset)

    def test_the_arguments_hold_until_shifted_and_a_function_has_its_own(self) -> None:
        def arguments(script: str, line: int = -1) -> object:
            found = values_at(script, {}, arguments=("--lint", "x"))
            spans = sorted(found, key=lambda span: (span.line, span.column or 0))
            span = spans[-1] if line < 0 else next(span for span in spans if span.line == line)
            return found[span].get(shell_values.ARGUMENTS)

        self.assertEqual(arguments('run "$@"'), frozenset({"--lint\x1fx"}))
        self.assertIsNone(arguments('shift\nrun "$@"'))
        self.assertEqual(arguments('set -- a b\nrun "$@"'), frozenset({"a\x1fb"}))  # literal words: known
        self.assertIsNone(arguments('set -- "$X" b\nrun "$@"'))
        self.assertIsNone(arguments('set a b\nrun "$@"'))
        self.assertEqual(arguments('set -euo pipefail\nset -e\nrun "$@"'), frozenset({"--lint\x1fx"}))
        # An `o` anywhere in a cluster takes the next word, as exit_status reads it (#856).
        self.assertEqual(arguments('set -oe pipefail\nrun "$@"'), frozenset({"--lint\x1fx"}))
        self.assertIsNone(arguments('f() {\n  run "$@"\n}\nf a\n', line=2))
        self.assertEqual(arguments('f() {\n  :\n}\nf a\nrun "$@"\n'), frozenset({"--lint\x1fx"}))

    def test_a_literal_replacement_is_known(self) -> None:
        """apache maven-verify: `GOAL="${GOAL//\\?run-its/run-its}"` on Maven 3 (ground-truth rule, 2026-12-07)."""
        goal = {"GOAL": '-P "?run-its" verify'}
        self.assertEqual(
            _at('GOAL="${GOAL//\\?run-its/run-its}"\nrun', "GOAL", given=goal), frozenset({'-P "run-its" verify'})
        )
        self.assertEqual(_at('X="${A/b/c}${A//b/d}"\nrun', "X", given={"A": "abba"}), frozenset({"acbaadda"}))
        for unknown in ("${GOAL//*/x}", "${GOAL/#-P/x}", "${GOAL//a/$Y}"):
            self.assertIsNone(_at(f'GOAL="{unknown}"\nrun', "GOAL", given=goal), unknown)

    def test_too_many_values_are_not_known(self) -> None:
        arms = " ".join(f"{index}) X={index};;" for index in range(shell_values.MOST_VALUES + 1))
        self.assertIsNone(_at(f"case $1 in {arms} esac\nrun $X", "X"))

    def test_the_variables_at_a_command_come_in_name_order(self) -> None:
        """So that two runs of one commit print a command's environment the same (#613)."""
        names = ("status", "budget", "zeta", "alpha", "mid", "omega", "beta", "kappa")
        found = values_at("".join(f"{name}=1\n" for name in names) + "run\n", {"given": "x", "able": "y"})
        self.assertEqual(list(found[max(found, key=lambda span: span.line)]), sorted({*names, "given", "able"}))


class ArrayTests(unittest.TestCase):
    """An array assigned words stands for them in `${name[@]}`, as a scalar does in `$name` (upstream #768)."""

    def test_an_array_s_elements_are_its_words(self) -> None:
        cases = {
            'X=(ctest -C Release)\nrun "${X[@]}"': frozenset({"ctest -C Release"}),
            'X=(ctest)\nX+=(-L unit)\nrun "${X[@]}"': frozenset({"ctest -L unit"}),
            'C=Debug\nX=(ctest -C $C)\nrun "${X[@]}"': frozenset({"ctest -C Debug"}),
            'if a; then X=(ctest); else X=(ctest -V); fi\nrun "${X[@]}"': frozenset({"ctest", "ctest -V"}),
        }
        for script, expected in cases.items():
            with self.subTest(script=script):
                self.assertEqual(_at(script, "X[@]"), expected)

    def test_an_array_not_all_of_whose_elements_are_known_is_not_known(self) -> None:
        for script in (
            "X=($(date))\nrun ${X[@]}",
            "X+=(-V)\nrun ${X[@]}",
            "X=(a)\nread X\nrun ${X[@]}",
            "X=(a 'b c')\nrun ${X[@]}",
        ):
            with self.subTest(script=script):
                self.assertIsNone(_at(script, "X[@]"))

    def test_an_appended_scalar_holds_both_parts(self) -> None:
        self.assertEqual(_at("X=a\nX+=b\nrun $X", "X"), frozenset({"ab"}))
        # A value may hold `=`.
        self.assertEqual(_at("X=-DA=1=2\nX+=-DB=2\nrun $X", "X"), frozenset({"-DA=1=2-DB=2"}))

    def test_a_scalar_assigned_to_an_array_leaves_the_rest_unknown(self) -> None:
        self.assertIsNone(_at("X=(a b)\nX=c\nrun ${X[@]}", "X[@]"))


class ShellValuesPathTests(unittest.TestCase):
    """What ends a path, and what a function leaves where it was called."""

    def test_values_put_together_past_the_most_are_not_known(self) -> None:
        """Three systems by three architectures make nine targets, more than `most_values`."""
        script = (
            "case $(uname -s) in Linux) OS=linux;; Darwin) OS=darwin;; *) OS=windows;; esac\n"
            "case $(uname -m) in x86_64) ARCH=amd64;; aarch64) ARCH=arm64;; *) ARCH=386;; esac\n"
            "TARGET=$OS-$ARCH\nrun $TARGET\n"
        )
        self.assertGreater(9, shell_values.MOST_VALUES)
        self.assertIsNone(_at(script, "TARGET"))

    def test_nothing_after_exit_is_reached(self) -> None:
        found = values_at("run a\nexit 0\nrun b && run c\n", {})
        self.assertEqual(sorted(span.line for span in found), [1, 2])

    def test_an_array_declared_without_a_value_is_not_known(self) -> None:
        self.assertIsNone(_at("IMAGES=alpine\ndeclare -a IMAGES\nrun $IMAGES", "IMAGES"))

    def test_a_function_called_again_with_the_same_values_leaves_the_same(self) -> None:
        self.assertEqual(_at("X=1\nlog() {\n  :\n}\nlog\nlog\nlog\nrun $X\n", "X"), frozenset({"1"}))

    def test_a_function_that_always_exits_ends_the_path_it_is_called_on(self) -> None:
        script = 'die() {\n  echo "$1" >&2\n  exit 1\n}\nX=1\nif a; then X=2; die oops; fi\nrun $X\n'
        self.assertEqual(_at(script, "X"), frozenset({"1"}))

    def test_a_local_variable_leaves_the_callers_value_as_it_was(self) -> None:
        self.assertEqual(_at("X=outer\nf() {\n  local X=inner\n}\nf\nrun $X\n", "X"), frozenset({"outer"}))


class OpenedTests(unittest.TestCase):
    def test_a_script_is_looked_through_once(self) -> None:
        """#977: what it sets and whether it opens files, worked out once for each script."""
        opens_files.cache_clear()  # earlier tests fill it
        self.assertIs(assigned("X=1"), assigned("X=1"))
        opens_files(". ./env.sh")
        opens_files(". ./env.sh")
        self.assertEqual(opens_files.cache_info().hits, 1)

    def test_only_a_command_that_sources_a_file_opens_an_unfollowed_function(self) -> None:
        """`cp a .` copies; `. ./env.sh` may set anything (#825)."""
        self.assertEqual(_at("X=1\nf() { cp a . && f; }\nf\necho $X", "X"), frozenset({"1"}))
        self.assertEqual(_at("X=1\nf() { . ./env.sh; f; }\nf\necho $X", "X"), "not set")
        self.assertIsNone(_at("X=1\nf() { . ./env.sh; f; }\nf\necho $X", shell_values.OPENED))
        # Past the call limit, the body is not followed: its `eval` opens what was set since (`X=1`).
        calls = "".join(f"Y={index}\nf\n" for index in range(CALLS))
        unfollowed = f"Y={CALLS}\nf\nrun $X\n"
        self.assertEqual(_at(f"f() {{\n  eval x\n}}\n{calls}X=1\n{unfollowed}", "X"), "not set")
        self.assertEqual(_at(f"f() {{\n  cp a b\n}}\n{calls}X=1\n{unfollowed}", "X"), frozenset({"1"}))
        # A recursive body that is one command sets nothing.
        self.assertEqual(_at("X=1\nf() f\nf\necho $X", "X"), frozenset({"1"}))


class DeclarationTests(unittest.TestCase):
    def test_a_declaration_sets_its_values_unless_it_declares_arrays(self) -> None:
        """`declare -A m` and `-a` declare arrays, whose values are not known; another option (`-x`, `+x`) sets the
        value; a name alone keeps the one it had (#824)."""
        cases = {
            ("declare -A m\necho", "m"): None,
            ("declare -a m=(x)\necho", "m"): None,
            ("declare -x CC=gcc\necho", "CC"): frozenset({"gcc"}),
            ("declare +x CC=gcc\necho", "CC"): frozenset({"gcc"}),
            ("X=a\ndeclare Y=$X\necho", "Y"): frozenset({"a"}),
            ("Y=1\ndeclare Y\necho", "Y"): frozenset({"1"}),
        }
        for (script, name), expected in cases.items():
            with self.subTest(script=script):
                self.assertEqual(_at(script, name), expected)
        # Single quotes keep `$` as text: not the variable's value.
        self.assertIsNone(_at("declare X='$HOME'\necho", "X", given={"HOME": "/h"}))

    def test_a_test_reads_what_the_script_set(self) -> None:
        """`if [ "$T" = 1 ]` with T set to 1 takes only its branch (#823)."""
        self.assertEqual(_at('T=1\nif [ "$T" = 1 ]; then X=a; else X=b; fi\necho', "X"), frozenset({"a"}))


class AssignedTests(unittest.TestCase):
    def test_what_a_script_may_set_is_read_from_its_commands(self) -> None:
        """Assignments, declarations, readers, loop variables, `${X:=…}` and arithmetic, in functions and subshells
        too; not a command's arguments (`make CC=gcc`, `echo foo=bar`) nor `unset` (#831)."""
        script = """\
A=1 B+=2
export C=3 D
declare -a E=(x)
read -r F G
printf -v H '%s' x
getopts ab I
for J in a b; do :; done
echo ${K:=k}
(( L = 1 ))
f() { local M=1; }
( N=1 )
make CC=gcc
echo foo=bar
CFLAGS=-O2 make
unset O
"""
        self.assertEqual(assigned(script), frozenset({"A", "B", "C", "E", "F", "G", "H", "I", "J", "K", "L", "M", "N"}))
        self.assertEqual(assigned("declare X=a=b"), frozenset({"X"}))


if __name__ == "__main__":
    unittest.main()
