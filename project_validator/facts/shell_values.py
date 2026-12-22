"""The values a POSIX shell script's variables may hold at each command, read from its syntax tree (upstream #482).

A variable's value at a command is the union of every assignment reaching it along every path: all `if` branches and
`case` arms, loop bodies run any number of times, function bodies where called; `exit` ends a path. It is known only
when each reaching assignment is text, known variables, or the script's given environment (`Command.env`). Anything
else (`$(…)`, `read`, `eval`, `source`) or more than `policy/limits.toml`'s `most_values` makes it None.
Example: after `if …; then RUNTIME="docker"; elif …; then RUNTIME="podman"; else exit 1; fi`, `$RUNTIME` is docker or
podman.

An array's elements (`X=(ctest -C Release)`, `X+=(-L unit)`) are its value as `X[@]` (`ARRAY`), the words
`"${X[@]}"` stands for; its `$X` is not followed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from itertools import product
from typing import Literal

from project_validator import policy_tables
from project_validator.facts.shell import guard_of
from project_validator.facts.shell_syntax import (
    Arithmetic,
    Assignment,
    Case,
    Compounded,
    For,
    Function,
    Group,
    If,
    Item,
    Loop,
    Pipeline,
    Script,
    Simple,
    Subshell,
    Substitution,
    Test,
    Text,
    Word,
    parse,
)
from project_validator.parsing import Span
from project_validator.templates import SHELL

_LIMITS = policy_tables.load("limits")["shell"]
MOST_VALUES: int = _LIMITS["most_values"]
# The script's arguments (`"$@"`) as one value joined by `ARGUMENT_SEPARATOR`; `shift` and `set` change them, and a
# function has its own.
ARGUMENTS = "@"
ARGUMENT_SEPARATOR = "\x1f"
# The suffix of the name an array's elements are held under, as `${X[@]}` names them.
ARRAY = "[@]"
# Present (as None) where `eval`/`source` may have set any variable, so one not listed may be set too.
OPENED = "\x1fopened"
# Loop body passes before whatever still changes becomes unknown.
_PASSES: int = _LIMITS["loop_passes"]
# Distinct inputs a function body is followed with; past that, what it sets is unknown.
_CALLS: int = _LIMITS["function_calls"]

type Values = frozenset[str] | None
"""What a variable may hold: each value, or None when not all are known."""


@dataclass(slots=True)
class _State:
    """The variables a path has set (others hold the given values), and whether `eval`/`source` may have set any,
    making the unset ones unknown too."""

    variables: dict[str, Values] = field(default_factory=dict)
    opened: bool = False

    def copy(self) -> _State:
        return _State(dict(self.variables), self.opened)


def _joined_values(first: Values, second: Values) -> Values:
    if first is None or second is None:
        return None
    union = first | second
    return union if len(union) <= MOST_VALUES else None


class _Analysis:
    """One walk of a script's tree, recording variable values at each simple command reached."""

    def __init__(self, given: Mapping[str, str], unset: Callable[[str], bool]) -> None:
        self.given, self.unset = given, unset
        self.functions: dict[str, Simple | Compounded] = {}
        self.calling: list[str] = []
        # Each function body's result per input state, and how many inputs it has been followed with.
        self.called: dict[tuple[str, tuple[object, ...]], _State | None] = {}
        self.followed: dict[str, int] = {}
        self.returned: list[list[_State]] = []
        self.at: dict[Span, _State] = {}

    # values

    def initial(self, state: _State, name: str) -> Values:
        if name in state.variables:
            return state.variables[name]
        if state.opened or name not in self.given:
            return None
        return frozenset({self.given[name]})

    def tested(self, state: _State, name: str) -> Values:
        """`name`'s values as a test reads them: "" where neither the job nor the script sets it (#823)."""
        if name not in state.variables and name not in self.given and not state.opened and self.unset(name):
            return frozenset({""})
        return self.initial(state, name)

    def join(self, first: _State | None, second: _State | None) -> _State | None:
        return second if first is None else self.extended(first, second)

    def extended(self, first: _State, second: _State | None) -> _State:
        """What holds after `first` or `second` (None, an ended path, adds nothing)."""
        if second is None:
            return first
        joined = _State(opened=first.opened or second.opened)
        for name in first.variables.keys() | second.variables.keys():
            joined.variables[name] = _joined_values(self.initial(first, name), self.initial(second, name))
        return joined

    def joined(self, states: Iterable[_State | None]) -> _State | None:
        result: _State | None = None
        for state in states:
            result = self.join(result, state)
        return result

    def substituted(self, written: str, state: _State) -> Values:
        replaced: dict[str, Values] = {}

        def stand_in(found: re.Match[str]) -> str:
            """`${X//pattern/text}` as a stand-in variable holding X's values with it replaced (`_REPLACED`)."""
            name = f"{_STAND_IN}{len(replaced)}"
            replaced[name] = _replaced(self.initial(state, found[1]), found)
            return "${" + name + "}"

        pieces = SHELL.pattern.split(_REPLACED.sub(stand_in, written))
        if any("$" in piece for piece in pieces[::3]):
            return None
        names = [braced or bare for braced, bare in zip(pieces[1::3], pieces[2::3], strict=True)]
        choices = [replaced[name] if name in replaced else self.initial(state, name) for name in names]
        if any(choice is None for choice in choices):
            return None
        results: set[str] = set()
        for chosen in product(*(sorted(choice or ()) for choice in choices)):
            results.add("".join(piece + value for piece, value in zip(pieces[::3], (*chosen, ""), strict=False)))
            if len(results) > MOST_VALUES:
                return None
        return frozenset(results)

    # walking

    def script(self, script: Script, state: _State | None, text: str) -> _State | None:
        for item in script.items:
            state = self.item(item, state, text)
        return state

    def item(self, item: Item, state: _State | None, text: str) -> _State | None:
        """An and-or list: each pipeline after the first may not run."""
        pipelines = item.list.pipelines
        state = self.pipeline(pipelines[0], state, text)
        for pipeline in pipelines[1:]:
            state = self.join(state, self.pipeline(pipeline, state.copy() if state else None, text))
        return state

    def pipeline(self, pipeline: Pipeline, state: _State | None, text: str) -> _State | None:
        """In a multi-command pipeline each command runs in a subshell, which sets nothing after it."""
        if state is None:
            return None
        commands = [command for command in pipeline.commands if not _empty(command)]
        if len(commands) == 1:
            return self.command(commands[0], state, text)
        for command in commands:
            self.command(command, state.copy(), text)
        return state

    def command(self, command: Simple | Compounded, state: _State, text: str) -> _State | None:
        if isinstance(command, Simple):
            return self.simple(command, state, text)
        inner = command.command
        if isinstance(inner, Subshell):
            self.script(inner.body, state.copy(), text)
            return state
        if isinstance(inner, Group):
            return self.script(inner.body, state, text)
        if isinstance(inner, If):
            return self.branches(inner, state, text)
        if isinstance(inner, (Loop, For)):
            return self.loop(inner, state, text)
        if isinstance(inner, Case):
            return self.case(inner, state, text)
        self.noted(inner, state, text)
        return state

    def case(self, command: Case, state: _State, text: str) -> _State | None:
        """Each arm's end, joined, with the state before unless a `*` arm catches the rest."""
        arms = [self.script(arm.body, state.copy(), text) for arm in command.items]
        matched = any(pattern.value == "*" for arm in command.items for pattern in arm.patterns)
        return self.joined(arms if matched else [state, *arms])

    def noted(self, command: Function | Test | Arithmetic, state: _State, text: str) -> None:
        """Record a function's body, a `[[ … ]]`'s state, or the names arithmetic may set."""
        if isinstance(command, Function):
            body = command.body
            self.functions[command.name] = body if isinstance(body, Simple) else Compounded(body, ())
        elif isinstance(command, Test):  # `[[ … ]]`: its operands are read here (`shell.Guard`)
            self.at[command.span] = self.joined([self.at.get(command.span), state.copy()]) or state.copy()
        elif isinstance(command, Arithmetic):
            _unknown(state, _arithmetic_names(text[command.start : command.end]))

    def branches(self, command: If, state: _State, text: str) -> _State | None:
        """Each branch's end, joined; a branch whose simple test is settled (`if [ "$#" = 0 ]` with the arguments
        known) runs, or not, as it says (see `test_holds`)."""
        ends: list[_State | None] = []
        current: _State | None = state
        for clause in command.clauses:
            current = self.script(clause.condition, current, text)
            holds = self.settled(clause.condition, current)
            if holds is False:
                continue
            ends.append(self.script(clause.body, current.copy() if current else None, text))
            if holds:
                return self.joined(ends)
        ends.append(self.script(command.otherwise, current, text) if command.otherwise is not None else current)
        return self.joined(ends)

    def settled(self, condition: Script, state: _State | None) -> bool | None:
        """Whether a branch's lone simple test certainly holds (True) or fails (False); None if not known."""
        if state is None or (found := guard_of(condition)) is None:
            return None
        words, holds, _span = found
        result = test_holds(words, lambda name: self.tested(state, name))
        return None if result is None else result == holds

    def loop(self, command: Loop | For, state: _State, text: str) -> _State | None:
        """Join the body's effect with the prior state until stable; what still changes after `_PASSES` is unknown."""
        current = state
        for _ in range(_PASSES):
            start = current.copy()
            if isinstance(command, For):
                start.variables[command.variable] = self.listed(command, current, text)
            entry = self.script(command.condition, start, text) if isinstance(command, Loop) else start
            after = self.extended(current, self.script(command.body, entry, text))
            if after == current:
                return after
            current = after
        _unknown(current, list(current.variables))
        return current

    def listed(self, command: For, state: _State, text: str) -> Values:
        """What a `for` loop's variable holds in a pass: one of its words (upstream #945). Not known without `in`, for
        a word with a substitution, or for a variable's value that word splitting would split."""
        if command.words is None:
            return None
        found: set[str] = set()
        for word in command.words:
            value = self.substituted(word.value, state) if _plain(word, text) else None
            if value is None or ("$" in word.value and _spaced(value)):
                return None
            found |= value
        return frozenset(found)  # joining the passes keeps no more than MOST_VALUES (`_joined_values`)

    def simple(self, command: Simple, state: _State, text: str) -> _State | None:
        for word in _words(command):
            for substitution in word.substitutions():
                self.script(substitution.script, state.copy(), text)  # a substitution sets nothing after it
            _unknown(state, _ASSIGNING.findall(word.value))
        if not command.words:
            for assignment in command.assignments:
                elements = self.elements(assignment, state, text)
                state.variables[assignment.name] = self.assigned(assignment, state, text)
                if elements is not False or assignment.name + ARRAY in state.variables:
                    # A scalar assignment to an array sets its first element: what the rest are is not followed.
                    state.variables[assignment.name + ARRAY] = None if elements is False else elements
            return state
        self.at[command.span] = self.joined([self.at.get(command.span), state.copy()]) or state.copy()
        return self.builtin(tuple(word.value for word in command.words), command, state, text)

    def assigned(self, assignment: Assignment, state: _State, text: str) -> Values:
        if assignment.elements is None and (program := _looked_up(assignment.value)):
            return frozenset({program})
        if assignment.elements is not None or not _plain(assignment.value, text):
            return None
        value = self.substituted(assignment.value.value.partition("=")[2], state)
        return self.appended(assignment, state, assignment.name, value, "")

    def elements(self, assignment: Assignment, state: _State, text: str) -> Values | Literal[False]:
        """An array assignment's elements joined by spaces (False for no array assignment), with those it appends to.
        Not known where an element holds whitespace (`("my prog" -x)`): joined, it would read as two words."""
        if assignment.elements is None:
            return False
        if not all(_plain(element, text) for element in assignment.elements):
            return None
        for element in assignment.elements:
            if _spaced(self.substituted(element.value, state)):
                return None
        value = self.substituted(" ".join(element.value for element in assignment.elements), state)
        return self.appended(assignment, state, assignment.name + ARRAY, value, " ")

    def appended(self, assignment: Assignment, state: _State, name: str, value: Values, separator: str) -> Values:
        """`value`, after what `name` held when the assignment appends (`X+=b`, `X+=(b)`)."""
        if not assignment.value.value.partition("=")[0].endswith("+"):
            return value
        before = self.initial(state, name)
        if before is None or value is None:
            return None
        return frozenset(f"{first}{separator}{second}" for first in before for second in value)

    def builtin(self, argv: tuple[str, ...], command: Simple, state: _State, text: str) -> _State | None:
        """A command's effect on variables: declarations set, readers make unknown, `eval`/`source` may set any,
        `exit` ends the path, `return` the function's, and a function call runs its body."""
        name = argv[0]
        if self.assigns(argv, command.words[1:], state, text):
            return state
        if name == "exit" or (name == "exec" and len(argv) > 1):
            return None
        if name == "return" and self.returned:
            self.returned[-1].append(state)
            return None
        if name in self.functions:
            return self.call(name, state, text)
        return state

    def assigns(self, argv: tuple[str, ...], words: tuple[Word, ...], state: _State, text: str) -> bool:
        """Apply a command's effect on variables to `state` (see `builtin`); whether it has one."""
        name = argv[0]
        if name in _DECLARES:
            self.declared(words, state, text)
        elif name in _READERS:
            _unknown(state, _read_names(name, argv[1:]))
        elif name == "eval" and (set_only := lone_assignment(" ".join(argv[1:]))):
            _unknown(state, [set_only])  # `eval "skip=\${SKIP_$1}"` sets only skip
        elif name in _OPENS:
            state.opened, state.variables = True, {}
        elif (
            name == "set"
            and argv[1:2] == ("--",)
            and all(_plain(word, text) and "$" not in word.value for word in words[1:])
        ):
            state.variables[ARGUMENTS] = frozenset({ARGUMENT_SEPARATOR.join(argv[2:])})  # `set -- -race ./...`
        elif name == "shift" or (name == "set" and _sets_arguments(argv[1:])):
            state.variables[ARGUMENTS] = None
        else:
            return False
        return True

    def declared(self, words: tuple[Word, ...], state: _State, text: str) -> None:
        arrays = any(word.value.startswith("-") and set(word.value) & {"a", "A"} for word in words)
        for word in words:  # an option (`-x`, `+x`) is no name
            target, equals, _value = word.value.partition("=")
            if equals and _NAME.fullmatch(target):
                state.variables[target] = self.declared_value(word, arrays, state, text)
            elif arrays and _NAME.fullmatch(target):
                state.variables[target] = None

    def declared_value(self, word: Word, arrays: bool, state: _State, text: str) -> Values:
        """What a declaration's `NAME=value` word sets: the program a lookup names (`export CC=$(which gcc)`; #824),
        else the value as written; not known in an array declaration."""
        if arrays:
            return None
        if program := _looked_up(word):
            return frozenset({program})
        return self.substituted(word.value.split("=", 1)[1], state) if _plain(word, text) else None

    def call(self, name: str, state: _State, text: str) -> _State | None:
        """Run a function body at its call, keeping `local` variables to it. Each distinct input is followed once, up
        to `_CALLS`; past that, or under recursion, what it may set is unknown."""
        body, key = self.functions[name], (name, _key(state))
        if key in self.called:
            return _copy(self.called[key])
        if name in self.calling or self.followed.get(name, 0) >= _CALLS:
            return _unsettled(state, body, text)
        self.followed[name] = self.followed.get(name, 0) + 1
        before = state.copy()
        state.variables[ARGUMENTS] = None  # the function's own
        self.calling.append(name)
        self.returned.append([])
        ended = self.command(body, state, text)
        returns = self.returned.pop()
        self.calling.pop()
        after = self.joined([ended, *returns])
        if after is not None:
            for local in _locals(body, text):
                after.variables.pop(local, None)
                if local in before.variables:
                    after.variables[local] = before.variables[local]
            after.variables[ARGUMENTS] = self.initial(before, ARGUMENTS)
        self.called[key] = _copy(after)
        return after


def _sets_arguments(words: tuple[str, ...]) -> bool:
    """Whether `set` replaces the arguments: `--` or a non-option word (not `set -e` or `set -o pipefail`)."""
    rest = iter(words)
    for word in rest:
        if word == "--" or not word.startswith(("-", "+")):
            return True
        if word.endswith("o"):
            next(rest, None)  # `-o pipefail`, and a cluster that ends with it (`-euo pipefail`)
    return False


def _key(state: _State) -> tuple[object, ...]:
    return (state.opened, *sorted(state.variables.items(), key=lambda item: item[0]))


def _copy(state: _State | None) -> _State | None:
    return state.copy() if state is not None else None


def _unsettled(state: _State, body: Simple | Compounded, text: str) -> _State:
    """An unfollowed function body's effect: what it assigns is unknown, or everything with `eval`/`source`."""
    if any(_opens(node) for node in _nodes(body)):
        return _State(opened=True)
    start, end = (body.start, body.end) if isinstance(body, Simple) else (body.command.start, body.command.end)
    written = text[start:end]
    after = state.copy()
    _unknown(after, [*assigned(written), *_EVAL_ASSIGNED.findall(written)])
    return after


# A single assignment word, its name literal (`skip=\${SKIP_$1}`): an `eval` of it sets only that variable.
_LONE_ASSIGNMENT = re.compile(r"""["']?([A-Za-z_]\w*)=[^\s"']*["']?""")
_EVAL_ASSIGNED = re.compile(r"""\beval\s+["']?([A-Za-z_]\w*)=""")


# A word that is one variable (`$X`, `${X}`), or the argument count (`$#`), as a test's operand.
_LONE_NAME = re.compile(r"\$(?:([A-Za-z_]\w*)|\{([A-Za-z_]\w*)\}|(#)|\{(#)\})")
_TEST_OPERATORS = ("=", "==", "!=")


def _operand(word: str, lookup: Callable[[str], Values]) -> Values:
    """What a test operand may be: a literal, or a variable's values (`lookup`); None when not known."""
    if (lone := _LONE_NAME.fullmatch(word)) is None:
        return None if "$" in word or "`" in word else frozenset({word})
    if lone[3] or lone[4]:
        arguments = lookup(ARGUMENTS)
        counts = (len(value.split(ARGUMENT_SEPARATOR)) if value else 0 for value in arguments or ())
        return None if arguments is None else frozenset(str(count) for count in counts)
    return lookup(lone[1] or lone[2])


def _test(words: tuple[str, ...], values: tuple[str, ...]) -> bool:
    """Whether a simple test of `words` holds with its operands' `values` (see `test_holds`)."""
    if len(words) == 2:
        return bool(values[0]) if words[0] == "-n" else not values[0]
    if len(words) == 1:
        return bool(values[0])
    return (values[0] == values[1]) != (words[1] == "!=")


def test_holds(words: tuple[str, ...], lookup: Callable[[str], Values]) -> bool | None:
    """Whether a simple test (`shell.Guard`'s words) holds for every value its operands may have (`lookup`): `-n`/`-z`,
    a lone word, or `=`/`==`/`!=` against a literal (`[[`'s right side only without glob characters); None when not
    one of these, not known, or it depends on the value (ground-truth rule, 2026-12-07)."""
    negated = words[:1] == ("!",)
    words = words[1:] if negated else words
    if (operands := _test_operands(words)) is None:
        return None
    choices = [_operand(word, lookup) for word in operands]
    if any(choice is None for choice in choices):
        return None
    results = {_test(words, chosen) for chosen in product(*(sorted(choice or ()) for choice in choices))}
    return None if len(results) != 1 else results.pop() != negated


def _test_operands(words: tuple[str, ...]) -> tuple[str, ...] | None:
    """The operands of a simple test `test_holds` judges; None when it is not one."""
    if len(words) == 2 and words[0] in ("-n", "-z"):
        return words[1:]
    if len(words) == 1:
        return words
    if len(words) == 3 and words[1] in _TEST_OPERATORS and not any(c in words[2] for c in "*?["):
        return (words[0], words[2])
    return None


def lone_assignment(text: str) -> str:
    """The variable `eval text` alone sets when `text` is one assignment word with a literal name, else ""."""
    found = _LONE_ASSIGNMENT.fullmatch(text.strip())
    return found[1] if found else ""


def _empty(command: Simple | Compounded) -> bool:
    """Whether a command is empty (before a `|` that opens a line)."""
    return isinstance(command, Simple) and not (command.words or command.assignments or command.redirections)


def _spaced(values: Values) -> bool:
    """Whether some value is not known or holds whitespace, which word splitting would split."""
    return values is None or any(char.isspace() for item in values for char in item)


def _plain(word: Word, text: str) -> bool:
    """Whether a word is only text and variables: no substitution, arithmetic, opaque text or single quote (where `$` is
    text)."""
    return all(isinstance(part, Text) for part in word.parts) and "'" not in text[word.start : word.end]


# policy/command_lines.toml: commands that print where a program is.
_LOOKUPS = tuple(tuple(found) for found in policy_tables.load("command_lines")["program_lookups"])
_PROGRAM_NAME = re.compile(r"[A-Za-z0-9_][\w.+-]*")


def _looked_up(value: Word) -> str:
    """The program a value that is only a lookup's output names (`$(which ctest)`, `$(command -v ctest)`), else ""."""
    match value.parts:
        case (Text(text=name), Substitution(script=script)) if name.endswith("="):
            command = _lone_command(script)
        case _:
            return ""
    if command is None:
        return ""
    # Read as the shell reads it: quotes removed, redirections apart (`$(which "gcc" 2>/dev/null)`; #824).
    words = [word.value for word in command.words]
    for lookup in _LOOKUPS:
        if tuple(words[:-1]) == lookup and len(words) == len(lookup) + 1 and _PROGRAM_NAME.fullmatch(words[-1]):
            return words[-1]
    return ""


def _lone_command(script: Script) -> Simple | None:
    """A script's one simple command, when it is only that (no list, pipe or compound)."""
    items = script.items
    pipelines = items[0].list.pipelines if len(items) == 1 else ()
    commands = pipelines[0].commands if len(pipelines) == 1 else ()
    return commands[0] if len(commands) == 1 and isinstance(commands[0], Simple) else None


def _unknown(state: _State, names: Iterable[str]) -> None:
    for name in names:
        state.variables[name] = None
        if name + ARRAY in state.variables:
            state.variables[name + ARRAY] = None


def _words(command: Simple) -> Iterator[Word]:
    for assignment in command.assignments:
        yield assignment.value
        yield from assignment.elements or ()
    yield from command.words
    yield from (redirection.target for redirection in command.redirections if redirection.target is not None)


def _read_names(name: str, words: tuple[str, ...]) -> list[str]:
    """The variables a reader sets: `read [-r] A B`, `getopts spec NAME`, `mapfile -t NAME`, `printf -v NAME`,
    `unset NAME`, `let x=1`."""
    if name == "let":
        return [found for word in words for found in _arithmetic_names(word)]
    if name == "printf":
        return [words[index + 1] for index, word in enumerate(words[:-1]) if word == "-v"]
    names = [word for word in words if _NAME.fullmatch(word)]
    if name == "getopts":
        return names[1:2]
    return names


def _arithmetic_names(written: str) -> list[str]:
    return [first or second for first, second in _ARITHMETIC.findall(written)]


def _locals(body: Simple | Compounded, text: str) -> list[str]:
    """The variables a function's body declares `local`."""
    start, end = (body.start, body.end) if isinstance(body, Simple) else (body.command.start, body.command.end)
    return [name for line in _LOCAL.findall(text[start:end]) for name in _NAMES.findall(line)]


_NAME = re.compile(r"[A-Za-z_]\w*")
_NAMES = re.compile(r"(?:^|\s)([A-Za-z_]\w*)(?==|\s|$)")
_LOCAL = re.compile(r"\blocal\b((?:[ \t]+[^\s;&|]+)+)")
# `$NAME` and `${NAME}` are substituted; any other `$` (`$1`, `${X:-y}`, `$(…)`) is unknown.
# `${X/pattern/text}` and `${X//pattern/text}` (every match), whose pattern and text are literal (`_replaced`).
_REPLACED = re.compile(r"\$\{([A-Za-z_]\w*)(//?)((?:\\.|[^/}\\])*)/([^}$`]*)\}")
_STAND_IN = "__replaced_"


def _replaced(values: Values, found: re.Match[str]) -> Values:
    """`values` with `found`'s pattern replaced by its text; None when a pattern is a glob or anchored (`/#`, `/%`)."""
    pattern = found[3]
    if values is None or not pattern or pattern[0] in "#%" or re.search(r"(?<!\\)[*?\[]", pattern):
        return None
    literal = re.sub(r"\\(.)", r"\1", pattern)
    count = -1 if found[2] == "//" else 1
    return frozenset(value.replace(literal, found[4], count) for value in values)


# An expansion that sets a variable: `${X:=default}`.
_ASSIGNING = re.compile(r"\$\{([A-Za-z_]\w*):?=")
_ARITHMETIC = re.compile(r"([A-Za-z_]\w*)\s*(?:(?:[-+*/%&|^]|<<|>>)?=(?!=)|\+\+|--)|(?:\+\+|--)\s*([A-Za-z_]\w*)")


def assigned(script: str) -> frozenset[str]:
    """The variables a script may set, wherever it may (in a function or subshell too): assignments, declarations
    (`export NAME=`), readers (`read NAME`), loop variables, `${NAME:=…}` and arithmetic. Not assignments given to a
    command (`CC=gcc make`) or as its arguments (`make CC=gcc`, `echo foo=bar`) (#831)."""
    return frozenset(name for node in _nodes(parse(script)) for name in _set_names(node, script))


def opens_files(script: str) -> bool:
    """Whether a script may run code it does not hold, which may set any variable: `.`, `source` or `eval` anywhere
    in it (in an `if` too), but an `eval` of one assignment (#825)."""
    return any(_opens(node) for node in _nodes(parse(script)))


def _opens(node: object) -> bool:
    """Whether `node` is a command that runs code it does not hold (see `opens_files`)."""
    if not isinstance(node, Simple) or not node.words:
        return False
    name, *rest = (word.value for word in node.words)
    return name in _OPENS and not (name == "eval" and len(rest) == 1 and lone_assignment(rest[0]))


def _nodes(node: object) -> Iterator[object]:
    """`node` and every syntax node it holds, a function's body and a substitution's script too."""
    yield node
    children = node if isinstance(node, tuple) else (getattr(node, name) for name in _fields(node))
    for child in children:
        yield from _nodes(child)


def _set_names(node: object, text: str) -> Iterator[str]:
    """The variables `node` itself may set (see `assigned`)."""
    if isinstance(node, Simple):
        yield from _simple_names(node)
    elif isinstance(node, For):
        yield node.variable
    elif isinstance(node, Arithmetic):
        yield from _arithmetic_names(text[node.start : node.end])
    elif isinstance(node, Word):
        yield from _ASSIGNING.findall(node.value)


def _fields(node: object) -> tuple[str, ...]:
    """The fields of a syntax node; none for text."""
    return tuple(found.name for found in fields(node)) if is_dataclass(node) else ()


def _simple_names(command: Simple) -> Iterator[str]:
    """The variables a simple command sets: its assignments when it is only those, or what a declaration or reader
    names."""
    if not command.words:
        yield from (assignment.name for assignment in command.assignments)
        return
    name, *rest = (word.value for word in command.words)
    if name in _DECLARES:
        yield from (target for word in rest if (target := word.partition("=")[0]) != word and _NAME.fullmatch(target))
    elif name in _READERS - {"unset"}:
        yield from _read_names(name, tuple(rest))


_DECLARES = frozenset({"export", "readonly", "local", "declare", "typeset"})
_READERS = frozenset({"read", "getopts", "mapfile", "readarray", "printf", "unset", "let"})
_OPENS = frozenset({"eval", "source", "."})


def values_at(
    script: str,
    given: Mapping[str, str],
    *,
    opaque: re.Pattern[str] | None = None,
    arguments: tuple[str, ...] | None = None,
    unset: Callable[[str], bool] = lambda _name: False,
) -> dict[Span, dict[str, Values]]:
    """For each reachable simple command (by span), the values of the variables set on the paths to it, those `given`,
    and the `arguments` (`ARGUMENTS`) when known. Unreached commands (in a function never called) are left out. A
    test of a variable `unset` names that the script has not set reads "" (#823)."""
    analysis = _Analysis(given, unset)
    start = _State()
    if arguments is not None:
        start.variables[ARGUMENTS] = frozenset({ARGUMENT_SEPARATOR.join(arguments)})
    # Not mutated (opaque): the values read opaque text (`${{`) as unknown with or without it.
    analysis.script(parse(script, opaque=opaque), start, script)  # pragma: no mutate
    return {
        span: {name: analysis.initial(state, name) for name in sorted({*state.variables, *given})}
        | ({OPENED: None} if state.opened else {})
        for span, state in analysis.at.items()
    }


__all__ = [
    "ARGUMENTS",
    "ARGUMENT_SEPARATOR",
    "ARRAY",
    "MOST_VALUES",
    "OPENED",
    "Values",
    "assigned",
    "test_holds",
    "values_at",
]
