"""The simple commands of the shell scripts CI runs, derived from their syntax tree (`facts.shell_syntax`).

Substitution commands (`$(…)`) come first, marked `nested`. An assignment alone (`X=$(detekt-cli …)`) has its
substitution's status, so that substitution's last command stands in for it, unmarked. Leading `NAME=value`
assignments are the environment. `[[ … ]]`, arithmetic and compound-command headers run nothing; here-document bodies
are data. Each command keeps what decides whether its failure fails the script (see `exit_status`).
`split_words`, `command_line` and `quoted` are the one place an embedded command line is split or joined.
"""

from __future__ import annotations

import functools
import re
import shlex
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace

from project_validator.facts.failing import ends_in_failure, fails
from project_validator.facts.shell_syntax import (
    CMD,
    POSIX,
    POWERSHELL,
    Assignment,
    Case,
    Clause,
    Compounded,
    Dialect,
    For,
    Function,
    Group,
    If,
    Item,
    Loop,
    Pipeline,
    Redirection,
    Script,
    ShellSyntaxError,
    Simple,
    Subshell,
    Test,
    Word,
    parse,
    words_in,
)
from project_validator.parsing import Span


@dataclass(frozen=True, slots=True, kw_only=True)
class ShellCommand:
    """A simple command, with what decides whether its failure fails the script (see `exit_status`)."""

    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    line: str
    # The operator after it on its line (`|`, `|&`, `&&`, `||`, `;`, `&`), or "" at the line's end.
    operator: str = ""
    # The keyword whose condition it is part of (`if`, `elif`, `while`, `until`), or `!`, which negates it.
    condition: str = ""
    # The command after `||` that can succeed, as written; "" when it fails again (`exit 1`) or goes past the line.
    fallback: str = ""
    # Whether the command after it reads its exit status (`$?`, `PIPESTATUS`).
    checked: bool = False
    # As an `if`/`elif` condition: whether its failure takes a branch that can only fail the script (`if ! git diff
    # --exit-code; then echo …; exit 1; fi`, #808).
    fails_branch: bool = False
    # Whether it runs in a command substitution, whose status the enclosing command decides.
    nested: bool = False
    # The commands piped into it, first to last; a compound command is `()`.
    piped: tuple[tuple[str, ...], ...] = ()
    # Whether nothing in the script runs after it when it runs: the script's last command, or the last of a branch
    # (`if`, `case`) of compound commands that end the script (upstream #775); not part of equality.
    ends: bool = field(default=False, compare=False)
    # Where it is in the script; not part of equality.
    span: Span | None = field(default=None, compare=False)
    # The simple tests that must hold for it to run (see `Guard`); not part of equality.
    guards: tuple[Guard, ...] = field(default=(), compare=False)
    # Run in the background (`&`): the variables its `$!` is recorded in before the next background command, and the
    # loop variables that go over them (`pids="$pids $!"`, `for pid in $pids`); see `exit_status.masked`.
    recorded: tuple[str, ...] = field(default=(), compare=False)
    # The files its redirections write, as written (`make > build.log`); not part of equality.
    writes: tuple[str, ...] = field(default=(), compare=False)


# A simple test an `if`/`elif` branch runs under: the test's words (`-n`, `$X`, without `[`/`]` or `test`), whether
# it must hold (False for a later branch or `else`), and where the test is. Only a lone `[ … ]`, `test …` or `[[ … ]]`
# condition gives one; other conditions leave their branches unguarded.
type Guard = tuple[tuple[str, ...], bool, Span]


def guard_of(condition: Script) -> Guard | None:
    """The guard a lone test as a branch's condition gives, or None."""
    if len(condition.items) != 1 or len((chain := condition.items[0].list).pipelines) != 1:
        return None
    pipeline = chain.pipelines[0]
    if len(pipeline.commands) != 1:
        return None
    command = pipeline.commands[0]
    span = command.span
    if isinstance(command, Simple):
        words = tuple(word.value for word in command.words)
        if words[:1] == ("[",) and words[-1:] == ("]",):
            words = words[1:-1]
        elif words[:1] == ("test",):
            words = words[1:]
        else:
            return None
    elif isinstance(command, Compounded) and isinstance(command.command, Test):
        words = tuple(word.value for word in command.command.words)
    else:
        return None
    return words, not pipeline.negated, span


def _lone(condition: Script) -> object:
    """The first command of a condition's one pipeline (negated or not), or None. It is the condition's lone plain
    command when it is also the last command read (`_Level.mark_failing`): not piped, nor compound."""
    if len(condition.items) != 1 or len((chain := condition.items[0].list).pipelines) != 1:
        return None
    return chain.pipelines[0].commands[0]


def _failure_branch(command: If, clause: Clause) -> Script | None:
    """The branch a clause's condition failing takes: its body when negated (`if ! cmd`), else the `else` of the last
    clause; None for an `elif` that follows (its own condition decides)."""
    if clause.condition.items[0].list.pipelines[0].negated:
        return clause.body
    return command.otherwise if clause is command.clauses[-1] else None


def _unless(guards: list[Guard | None]) -> tuple[Guard, ...]:
    """What a later branch (or `else`) needs: each earlier test that gave a guard failed."""
    return tuple((words, not holds, span) for found in guards if found is not None for words, holds, span in (found,))


@dataclass(frozen=True, slots=True, kw_only=True)
class Unsplittable:
    """A syntax error in a script (an unclosed quote, an `if` without `fi`), with its line, reason and span.

    The commands around it, and in it as far as they can be read, are still split."""

    line: str
    reason: str
    span: Span | None = None


def split_words(text: str, *, comments: bool = False) -> tuple[str, ...]:
    """The words of an embedded command line (an action's `args`, an alias) as a POSIX shell splits them.

    With `comments`, a `#` word and the rest are dropped. Raises `ShellSyntaxError` when they do not split."""
    try:
        return tuple(shlex.split(text, comments=comments))
    except ValueError as error:
        raise ShellSyntaxError(str(error)) from error


def command_line(argv: Iterable[str]) -> str:
    """`argv` as one command line that `split_words` splits back into the same words."""
    return shlex.join(argv)


def quoted(word: str) -> str:
    """`word` quoted for a POSIX shell, if needed."""
    return shlex.quote(word)


# What reads the exit status of the command before.
READS_STATUS = re.compile(r"\$\?|\$\{\?\}|PIPESTATUS")
# The longest fallback named whole; a longer one is named by its program.
_FALLBACK_SHOWN = 24
# PowerShell has no compound commands in the tree: its keywords and braces are plain words, handled here (#828).
# Its keywords before a block, in any case: those whose test is a condition, those whose header runs nothing (a
# loop's, a handler's, a definition's, a named block's), and the rest. A switch's labels run nothing either.
_POWERSHELL_CONDITIONS = frozenset({"if", "elseif", "while", "until"})
_POWERSHELL_HEADERS = frozenset(
    {"foreach", "for", "catch", "trap", "function", "filter", "switch", "param", "begin", "process", "end", "class"}
)
_POWERSHELL_KEYWORDS = _POWERSHELL_CONDITIONS | _POWERSHELL_HEADERS | {"else", "do", "try", "finally"}


# Programs that only fail (`false`, policy/inert_commands.toml), and an exit status that is not 0.
# `set`'s one-letter options that are named ones (`-e` is `-o errexit`).
_SET_LETTERS = {"e": "errexit", "u": "nounset", "x": "xtrace"}


def set_words(words: Sequence[str]) -> tuple[list[tuple[bool, str]], bool]:
    """The options `set` words turn on or off (`-euo pipefail`: errexit, nounset, pipefail on; `+e` off), and whether
    they replace the arguments: `--`, or a word after the options (#856). An `o` anywhere in a cluster takes the next
    word."""
    options: list[tuple[bool, str]] = []
    rest = iter(words)
    for word in rest:
        if word == "--":
            return options, True
        if len(word) < 2 or word[0] not in "-+":
            # A lone `-` or `+` ends the options; arguments follow it, if any.
            return options, word not in ("-", "+") or next(rest, None) is not None
        if word.startswith("--"):
            continue
        for letter in word[1:]:
            options.append((word[0] == "-", next(rest, "") if letter == "o" else _SET_LETTERS.get(letter, letter)))
    return options, False


@dataclass(slots=True)
class _Found:
    """A simple command before the flags that depend on its neighbours are set."""

    command: Simple
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    operator: str
    condition: str
    # After `||`: the pipelines that run when it fails, to the end of the and-or list.
    rest: tuple[Pipeline, ...] = ()
    checked: bool = False
    piped: tuple[tuple[str, ...], ...] = ()
    guards: tuple[Guard, ...] = ()
    recorded: tuple[str, ...] = ()
    ends: bool = False
    fails_branch: bool = False
    # What the compound commands around it redirect their output to (`{ echo a; } > out`).
    enclosing: tuple[str, ...] = ()


# An assignment of the last background job's process id (`pid=$!`, `PIDS="$PIDS $!"`, `pids+=($!)`).
_RECORDS_PID = re.compile(r"(?<![\w$])([A-Za-z_]\w*)\+?=(?:\(|\"[^\"\n]*?|[^\s;&|\"(]*)\$!")


def _recorded(text: str, region: str) -> tuple[str, ...]:
    """The variables `region` records `$!` in, and the `for` loop variables in `text` that go over them."""
    names = list(dict.fromkeys(_RECORDS_PID.findall(region)))
    for name in tuple(names):
        over = re.compile(rf"\bfor\s+([A-Za-z_]\w*)\s+in\s+[^;\n]*\$\{{?{name}\b")
        names.extend(alias for alias in over.findall(text) if alias not in names)
    return tuple(names)


@dataclass(slots=True)
class _Level:
    """The commands of one script (whole or a substitution's), collected while walking the tree."""

    text: str
    root: Script
    dialect: Dialect
    found: list[_Found] = field(default_factory=list)
    substitutions: list[Word] = field(default_factory=list)  # the words that hold them, in order
    guards: tuple[Guard, ...] = ()  # the tests the branch being walked runs under
    tail: bool = False  # whether what is walked ends the script: nothing after it runs
    braces: list[bool] = field(default_factory=list)  # PowerShell's open blocks: whether each is a switch's body

    def line(self, offset: int) -> int:
        return self.root.line_of(offset)

    def line_text(self, index: int) -> str:
        start, end = self.root.lines[index]
        continuation = re.compile(re.escape(self.dialect.escape) + r"\r?\n")
        return continuation.sub(" ", self.text[start:end]).strip()

    # walking the tree

    def script(self, script: Script, condition: str = "", *, tail: bool = False) -> None:
        for index, item in enumerate(script.items):
            self.item(item, condition, tail=tail and index == len(script.items) - 1)

    def item(self, item: Item, condition: str, *, tail: bool) -> None:
        chain = item.list
        for index, pipeline in enumerate(chain.pipelines):
            after = chain.operators[index] if index < len(chain.operators) else item.terminator
            rest = chain.pipelines[index + 1 :] if after == "||" else ()
            self.tail = tail and index == len(chain.pipelines) - 1
            self.pipeline(pipeline, after, rest, condition)

    def pipeline(self, pipeline: Pipeline, after: str, rest: tuple[Pipeline, ...], condition: str) -> None:
        piped: list[tuple[str, ...]] = []
        tail = self.tail
        for index, command in enumerate(pipeline.commands):
            last = index == len(pipeline.commands) - 1
            self.tail = tail and last
            operator = after if last else pipeline.operators[index]
            negated = "!" if pipeline.negated and index == 0 else ""
            # A piped command's status reaches `||` only through the pipe's last command.
            given = rest if last else ()  # pragma: no mutate
            if isinstance(command, Simple):
                found = len(self.found)
                self.simple(command, operator, condition or negated, given, tuple(piped))
                piped.append(self.found[-1].argv if len(self.found) > found else ())
            else:
                self.compound(command, operator, condition or negated, given)
                piped.append(())

    def simple(
        self,
        command: Simple,
        operator: str = "",
        condition: str = "",
        rest: tuple[Pipeline, ...] = (),
        piped: tuple[tuple[str, ...], ...] = (),
    ) -> None:
        if self.dialect is POWERSHELL and any(map(_brace, command.words)):
            blocks = _blocks(command, self.braces)
            # A PowerShell block's body is its own commands (`if ($x) { make }`; #828); the last part has the operator.
            for index, block in enumerate(blocks):
                last = index == len(blocks) - 1
                self.simple(block, operator if last else "", condition, rest if last else (), piped)
            return
        self.substitutions.extend(words_in(command))
        argv = tuple(word.value for word in command.words)
        if self.dialect is POWERSHELL:
            # No PowerShell input reaches here under a condition: it parses to no `!` or condition-bearing compound.
            argv, condition = self.powershell_words(command, argv, condition)  # pragma: no mutate
        elif self.dialect is CMD:
            argv = _cmd_words(argv)
        env = tuple((assignment.name, _assigned(assignment)) for assignment in command.assignments)
        if argv or any(next(word.substitutions(), None) for word in words_in(command)):
            # An assignment or redirection alone (`X=$(detekt-cli …)`) runs nothing itself, but has its substitution's
            # status.
            found = _Found(
                command, argv, env, operator, condition, rest, piped=piped, guards=self.guards, ends=self.tail
            )
            self.found.append(found)

    @staticmethod
    def powershell_words(command: Simple, argv: tuple[str, ...], condition: str) -> tuple[tuple[str, ...], str]:
        """PowerShell words with a leading keyword dropped (braces part keywords: `_blocks`): a condition keyword's
        test is a condition, never an assignment; a loop's or handler's header or a block's keyword runs nothing
        (#828)."""
        if not argv:
            return argv, condition
        keyword = argv[0].lower()  # keywords are written in any case
        if keyword not in _POWERSHELL_KEYWORDS:
            return _powershell_assigned(command.words, argv), condition
        if keyword not in _POWERSHELL_CONDITIONS:
            return (), condition
        return argv[1:], argv[0]

    def compound(
        self, command: Compounded, operator: str = "", condition: str = "", rest: tuple[Pipeline, ...] = ()
    ) -> None:
        before = len(self.found)
        inner = command.command
        for redirection in command.redirections:
            if redirection.target is not None:
                self.substitutions.append(redirection.target)
        tail, self.tail = self.tail, False
        if isinstance(inner, (Subshell, Group)):
            self.script(inner.body, condition, tail=tail)
        elif isinstance(inner, If):
            self.branches(inner, tail=tail)
        elif isinstance(inner, Loop):
            self.script(inner.condition, inner.keyword)
            self.script(inner.body)
        else:
            self.other(inner, tail=tail)
        written = _written(command.redirections)
        for found in self.found[before:]:
            found.enclosing += written
        self.inherit(before, inner.end, operator, rest)

    def branches(self, command: If, *, tail: bool) -> None:
        outer, earlier = self.guards, list[Guard | None]()
        for clause in command.clauses:
            self.guards = outer + _unless(earlier)
            self.script(clause.condition, clause.keyword)
            self.mark_failing(command, clause)
            guard = guard_of(clause.condition)
            self.guards = outer + _unless(earlier) + ((guard,) if guard is not None else ())
            self.script(clause.body, tail=tail)
            earlier.append(guard)
        if command.otherwise is not None:
            self.guards = outer + _unless(earlier)
            self.script(command.otherwise, tail=tail)
        self.guards = outer

    def mark_failing(self, command: If, clause: Clause) -> None:
        """Mark a clause's lone condition command when the branch its failure takes can only fail the script."""
        if not self.found or self.found[-1].command is not _lone(clause.condition):
            return
        branch = _failure_branch(command, clause)
        self.found[-1].fails_branch = branch is not None and ends_in_failure(branch)

    def other(self, command: object, *, tail: bool) -> None:
        if isinstance(command, For):
            self.substitutions.extend(command.words or ())
            self.script(command.body)
        elif isinstance(command, Case):
            self.substitutions.extend([command.subject] if command.subject else [])
            for case_item in command.items:
                self.substitutions.extend(case_item.patterns)
                self.script(case_item.body, tail=tail)
        elif isinstance(command, Test):
            self.substitutions.extend(command.words)
        elif isinstance(command, Function):
            body = command.body
            self.compound(Compounded(body, ())) if not isinstance(body, Simple) else self.simple(body)

    def inherit(self, before: int, end: int, operator: str, rest: tuple[Pipeline, ...]) -> None:
        """Give a compound command's operator to its last command if that ends the line without one
        (`(cd x && make) || true`)."""
        if len(self.found) == before:
            return
        last = self.found[-1]
        if not last.operator and self.line(last.command.start) == self.line(end - 1):
            last.operator, last.rest = operator, rest

    # the flags that need neighbours

    def settle(self) -> None:
        commands = self.found
        for index, found in enumerate(commands):
            line = self.line(found.command.start)
            following = commands[index + 1] if index + 1 < len(commands) else None
            if following is not None and self.line(following.command.start) == line:
                region = self.text[found.command.end : following.command.end]
            else:
                region = self.text[found.command.end : self.root.lines[line][1]]
            found.checked = bool(READS_STATUS.search(region))
        background = [index for index, found in enumerate(commands) if found.operator == "&"]
        for number, index in enumerate(background):
            end = commands[background[number + 1]].command.start if number + 1 < len(background) else len(self.text)
            commands[index].recorded = _recorded(self.text, self.text[commands[index].command.end : end])

    def fallback(self, found: _Found) -> str:
        """`ShellCommand.fallback`: "" when it fails again (`exit 1`), tests the status, or goes past the line."""
        if not found.rest:  # it is followed by `||`
            return ""
        start, end = _extent(found.rest[0]), _extent(found.rest[-1])
        line = self.line(found.command.start)
        if self.line(end[1] - 1) != line or READS_STATUS.search(self.text[start[0] : end[1]]):
            return ""
        # Walking reads no text.
        level = _Level(self.text, self.root, self.dialect)  # pragma: no mutate
        for pipeline in found.rest:
            # Only the words of what follows `||` are read, not its operators or conditions.
            level.pipeline(pipeline, "", (), "")  # pragma: no mutate
        commands = [other for other in level.found if other.argv]
        if not commands or any(fails(other.argv, after_failure=True) for other in commands):
            return ""
        text = " ".join(commands[0].argv)
        return text if len(text) <= _FALLBACK_SHOWN else f"{commands[0].argv[0]} …"

    # the stream

    def stream(self) -> Iterator[ShellCommand | Unsplittable]:
        """Per line: substitution commands, errors, then the line's commands. A line's last command is held until the
        next line, which may read its exit status."""
        self.settle()
        by_line: dict[int, list[_Found]] = {}
        for found in self.found:
            by_line.setdefault(self.line(found.command.start), []).append(found)
        last: ShellCommand | None = None
        for index in range(len(self.root.lines)):
            text = self.line_text(index)
            if last is not None:
                yield replace(last, checked=True) if READS_STATUS.search(text) else last
            found_on = by_line.get(index, [])
            yield from self.nested_on(index, _outside([found.command for found in found_on if not found.argv]))
            yield from self.errors_on(index, text)
            commands = [command for found in found_on for command in self.commands_of(found, text)]
            tail = commands[-1] if commands else None
            last = tail if isinstance(tail, ShellCommand) else None
            yield from commands[:-1] if last is not None else commands
        if last is not None:
            yield last

    def errors_on(self, line: int, text: str) -> Iterator[Unsplittable]:
        """The syntax errors on a line."""
        for error in self.root.errors:
            if self.line(error.offset) == line:
                yield Unsplittable(line=text, reason=error.message, span=error.span)

    def nested_on(
        self, line: int, chosen: Callable[[Word], bool] = lambda _word: True
    ) -> Iterator[ShellCommand | Unsplittable]:
        """The commands of the `chosen` substitutions on a line, in order, marked `nested`. Each runs under the tests
        of the command it is part of (upstream #776)."""
        words = sorted(
            (word for word in self.substitutions if self.line(word.start) == line and chosen(word)),
            key=lambda w: w.start,
        )
        for word in words:
            guards = next((found.guards for found in self.found if _within(word, found.command)), ())
            for substitution in word.substitutions():
                for inner in _derived(self.text, substitution.script, self.dialect):
                    yield _nested(inner, guards)

    def commands_of(self, found: _Found, line: str) -> list[ShellCommand | Unsplittable]:
        """The command `found` is; for an assignment alone, its substitutions' commands, the last taking the
        assignment's status fields."""
        if found.argv:
            return [self.shell_command(found, line)]
        inner = list(self.nested_on(self.line(found.command.start), lambda word: _within(word, found.command)))
        last = max((index for index, command in enumerate(inner) if isinstance(command, ShellCommand)), default=-1)
        if last >= 0:
            stand_in = self.shell_command(found, line)
            inner[last] = replace(inner[last], **{key: getattr(stand_in, key) for key in _STATUS_FIELDS})
        return inner

    def shell_command(self, found: _Found, line: str) -> ShellCommand:
        return ShellCommand(
            argv=found.argv,
            env=found.env,
            line=line,
            operator=found.operator,
            condition=found.condition,
            fallback=self.fallback(found),
            checked=found.checked,
            piped=found.piped,
            span=found.command.span,
            guards=found.guards,
            recorded=found.recorded,
            ends=found.ends,
            fails_branch=found.fails_branch,
            writes=(*_written(found.command.redirections), *found.enclosing),
        )


# cmd words before the command a line runs; a leading `@` (no echo) is stripped separately.
_CMD_PREFIXES = frozenset({"else", "call"})
# cmd `if` tests taking one word (`if exist build`), and its comparisons (`if %A% EQU 1`).
_CMD_TESTS = frozenset({"errorlevel", "exist", "defined", "cmdextversion"})
_CMD_COMPARISONS = frozenset({"==", "equ", "neq", "lss", "leq", "gtr", "geq"})


def _cmd_words(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The command a cmd line runs, without `@`, an `if` test, a `for` header, `else` or `call`; none for a label."""
    while argv:
        head = argv[0].lower()
        if head.startswith("@"):
            argv = (argv[0][1:], *argv[1:]) if len(argv[0]) > 1 else argv[1:]
        elif head == "if":
            argv = _after_cmd_test(argv[1:])
        elif head == "for":
            lowered = [word.lower() for word in argv]
            argv = argv[lowered.index("do") + 1 :] if "do" in lowered else ()
        elif head in _CMD_PREFIXES:
            argv = argv[1:]
        else:
            break
    return () if argv[:1] and argv[0].startswith(":") else argv


def _after_cmd_test(words: tuple[str, ...]) -> tuple[str, ...]:
    """The command after a cmd `if` test (`[/i] [not] exist build`, `"%A%"=="b"`, `%A% EQU 1`)."""
    while words[:1] and words[0].lower() in ("/i", "not"):
        words = words[1:]
    if words[:1] and words[0].lower() in _CMD_TESTS:
        return words[2:]
    if len(words) > 1 and words[1].lower() in _CMD_COMPARISONS:
        return words[3:]
    return words[1:]


def _brace(word: Word) -> bool:
    return not word.quoted and word.value in ("{", "}", "{}")


def _blocks(command: Simple, braces: list[bool]) -> list[Simple]:
    """A PowerShell command with braces split at them (`if ($x) { make } else { ninja }`, `{}` empty): each part, but a
    switch's labels (`'a' { make }`). The first part keeps the assignments and the redirections (whose substitutions
    run before the line's commands). `braces` are the blocks open before it, updated: whether each is a switch's."""
    parts: list[tuple[list[Word], bool]] = [([], bool(braces) and braces[-1])]
    for word in command.words:
        if not _brace(word):
            parts[-1][0].append(word)
            continue
        if word.value != "}":  # `{` or `{}`
            header = parts[-1][0]
            braces.append(bool(header) and header[0].value.lower() == "switch")
        if word.value != "{" and braces:  # `}` or `{}`
            braces.pop()
        parts.append(([], bool(braces) and braces[-1]))
    found = [(words, label) for words, label in parts if words]
    if not found:
        return []  # braces alone (`}`)
    (first, first_label), *rest = found
    kept = [] if first_label else [_part(first, command.assignments, command.redirections)]
    return [*kept, *(_part(words, (), ()) for words, label in rest if not label)]


def _part(words: list[Word], assignments: tuple[Assignment, ...], redirections: tuple[Redirection, ...]) -> Simple:
    """One part of a command split at its braces, spanning its words."""
    start, end = words[0].span, words[-1].span
    return Simple(
        assignments,
        tuple(words),
        redirections,
        words[0].start,
        words[-1].end,
        Span(start.line, start.column, end.end_line, end.end_column),
    )


# PowerShell assignment operators, and a command name that may start the assigned value (`$r = gh …`).
_POWERSHELL_ASSIGNMENT = frozenset({"=", "+=", "-=", "*=", "/=", "%=", "??="})
_POWERSHELL_COMMAND = re.compile(r"[A-Za-z][\w.-]*")


def _powershell_assigned(words: tuple[Word, ...], argv: tuple[str, ...]) -> tuple[str, ...]:
    """For a PowerShell assignment, the assigned value if it starts with a command name, else nothing."""
    if len(argv) < 2 or not argv[0].startswith("$") or argv[1] not in _POWERSHELL_ASSIGNMENT:
        return argv
    value = words[2:]
    if value and not value[0].quoted and _POWERSHELL_COMMAND.fullmatch(value[0].value):
        return argv[2:]
    return ()


def _extent(pipeline: Pipeline) -> tuple[int, int]:
    first, last = pipeline.commands[0], pipeline.commands[-1]
    return first.start, last.end


def _assigned(assignment: Assignment) -> str:
    """An assignment's value: the text after `=`, or an array's elements joined by spaces."""
    if assignment.elements is not None:
        return " ".join(element.value for element in assignment.elements)
    return assignment.value.value.split("=", 1)[1]


# What a command takes from the assignment it stands in for (see `_Level.commands_of`).
_STATUS_FIELDS = ("operator", "condition", "fallback", "checked", "nested", "ends")


def _within(word: Word, command: Simple) -> bool:
    return command.start <= word.start < command.end


def _outside(commands: list[Simple]) -> Callable[[Word], bool]:
    """Whether a word is outside all `commands` (lone assignments; see `_Level.commands_of`)."""
    return lambda word: not any(_within(word, command) for command in commands)


def _nested(found: ShellCommand | Unsplittable, guards: tuple[Guard, ...]) -> ShellCommand | Unsplittable:
    """`found` as a substitution's command, under the `guards` of the command the substitution is part of."""
    return replace(found, nested=True, guards=guards + found.guards) if isinstance(found, ShellCommand) else found


def _derived(text: str, script: Script, dialect: Dialect) -> Iterator[ShellCommand | Unsplittable]:
    level = _Level(text, script, dialect)
    level.script(script, tail=True)
    return level.stream()


# Redirections that write a file (`>`, `>>`, `&>`): not `>&2`, whose target is a descriptor.
_WRITING = frozenset({">", ">>", ">|", "&>", "&>>"})
# Programs whose operands are files they write.
_FILE_WRITERS = frozenset({"tee", "touch"})


@functools.lru_cache(maxsize=4096)  # pragma: no mutate (any size caches; lines repeat across jobs)
def _written(redirections: tuple[Redirection, ...]) -> tuple[str, ...]:
    """The files `redirections` write to."""
    return tuple(
        redirection.target.value
        for redirection in redirections
        if redirection.operator in _WRITING and redirection.target is not None
    )


def file_operands(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The files a command's `argv` writes as operands: `tee` and `touch`'s. A wrapper's (`sudo tee`) are its launched
    command's."""
    if not argv or argv[0] not in _FILE_WRITERS:
        return ()
    return tuple(word for word in argv[1:] if not word.startswith("-"))


def written_paths(line: str) -> tuple[str, ...]:
    """The files a command line writes, as written: its redirections' targets, a compound command's included, and the
    operands of `tee` and `touch` (#856)."""
    found: list[str] = []
    for command in split_script(line):
        if isinstance(command, ShellCommand):
            found.extend((*command.writes, *file_operands(command.argv)))
    return tuple(found)


def split_script(
    script: str, opaque: re.Pattern[str] | None = None, *, dialect: Dialect = POSIX
) -> Iterator[ShellCommand | Unsplittable]:
    """The simple commands of `script`, in order, each with its line; substitution commands come first.

    Text matching `opaque` (a CI expression evaluated before the shell runs) is kept as written inside its word. The
    script is read in its shell's `dialect` (`POWERSHELL`: backquote escapes, backslash is text).
    """
    yield from _derived(script, parse(script, opaque=opaque, dialect=dialect), dialect)


__all__ = [
    "CMD",
    "POSIX",
    "POWERSHELL",
    "READS_STATUS",
    "Dialect",
    "Guard",
    "ShellCommand",
    "ShellSyntaxError",
    "Unsplittable",
    "command_line",
    "file_operands",
    "guard_of",
    "quoted",
    "set_words",
    "split_script",
    "split_words",
    "written_paths",
]
