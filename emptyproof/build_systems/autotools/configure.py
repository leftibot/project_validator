"""Evaluating `configure.ac` without running it: shell variables (`CFLAGS="$CFLAGS -Wall"`) per build, `AC_SUBST`
variables, and `AM_CONDITIONAL`s.

Every branch is followed in the builds its test names: a compiler test (`test "x$GCC" = xyes`) decides the compiler;
any other test is a requirement. `AS_IF`/`AS_CASE` branch; `AC_ARG_ENABLE`/`AC_ARG_WITH` run one action or the other;
flag checks (`AX_CHECK_COMPILE_FLAG`, `gl_WARN_ADD`) add flags where the compiler accepts them; the file's own macros
run their body. Other macros' arguments are read as code behind a requirement each. Loop bodies are read once.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from emptyproof import policy_tables
from emptyproof.build_systems.autotools.configure_syntax import Macro, Source, Statement, parse
from emptyproof.build_systems.cmake.evaluation import TOO_COMPLEX, Scope
from emptyproof.build_systems.cmake.values import Item
from emptyproof.facts import Origin
from emptyproof.facts.conditions import (
    ALWAYS,
    NEVER,
    Condition,
    approximations,
    both,
    bounded,
    either,
    negated,
    only,
    requiring,
    step,
)
from emptyproof.parsing import Problem
from emptyproof.tools.toolchains import GCC_LIKE

# How deep calls to the file's own macros are followed.
MOST_DEFINED_CALLS: int = policy_tables.load("limits")["autoconf"]["most_defined_calls"]
# Language under test (`AC_LANG_PUSH([C++])`) -> the flags variable a flag macro adds to by default.
_FLAGS_OF = {"C": "CFLAGS", "C++": "CXXFLAGS"}
_LANGUAGES = {"C": "C", "C++": "C++", "CXX": "C++"}
_DEFINITIONS = frozenset({"AC_DEFUN", "AC_DEFUN_ONCE", "AU_DEFUN", "m4_define", "m4_defun", "define"})
# A compiler-kind test: autoconf sets these to `yes` for a GCC-like compiler.
_GCC_TEST = re.compile(
    r'^"?x?"?\$\{?(?:GCC|GXX|ac_cv_c_compiler_gnu|ac_cv_cxx_compiler_gnu)\}?"?\s*(=|!=)\s*"?x?yes"?$'
)
# Keywords of `if` and `case`, and those that change nothing (loop bodies are read once).
_BRANCHING = frozenset({"if", "elif", "else", "fi", "case", "esac", ";;"})
_LEADING = frozenset({"then", "do", "done", "else", "{", "}"})
_PATTERN = re.compile(r"^\(?(?P<pattern>[^()\s][^()]*)\)(?P<command>.*)$")
_ASSIGNMENT = re.compile(r"(?:export\s+)?(?P<name>[A-Za-z_]\w*)=")
_REFERENCE = re.compile(r"^\$(?:\{(?P<braced>[A-Za-z_]\w*)\}|(?P<bare>[A-Za-z_]\w*))$")


@dataclass(slots=True)
class Configure:
    """What a configure.ac sets: variables, substitutions, Automake conditionals, and what it could not follow."""

    path: str
    variables: Scope = field(default_factory=Scope)
    substituted: set[str] = field(default_factory=set)
    conditionals: dict[str, Condition] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)


@dataclass(slots=True)
class _Branch:
    """An `if` or `case` being read: its builds, those left by earlier branches, the current branch's, and a `case`'s
    word."""

    base: Condition
    remaining: Condition
    current: Condition
    word: str | None = None


def evaluate(path: str, text: str) -> Configure:
    """The evaluation of the configure.ac at `path`."""
    evaluation = _Evaluation(path, Source.of(text))
    for node in parse(evaluation.source, 0, len(text)).nodes:
        if isinstance(node, Macro) and node.name in _DEFINITIONS:
            evaluation.define(node, ALWAYS)
    with bounded(evaluation.where):
        evaluation.run(0, len(text), ALWAYS)
    return evaluation.found


class _Evaluation:
    def __init__(self, path: str, source: Source) -> None:
        self.source, self.found = source, Configure(path)
        self.defined: dict[str, tuple[int, int]] = {}
        self.languages = ["C"]
        self.depth = 0
        self.at = 0

    def where(self) -> str:
        return f"{self.found.path}:{self.source.span(self.at, self.at + 1).line}"

    def origin(self, start: int, end: int) -> Origin:
        return Origin(path=self.found.path, span=self.source.span(start, end))

    def run(self, start: int, end: int, when: Condition) -> None:
        """Read the code from `start` to `end` in the builds `when` names."""
        parsed = parse(self.source, start, end, frozenset(self.defined))
        self.found.problems += parsed.problems
        branches: list[_Branch] = []
        for node in parsed.nodes:
            self.at, before = node.start, approximations()
            step()
            current = branches[-1].current if branches else when
            if isinstance(node, Macro):
                self.macro(node, current)
            else:
                self.statement(node, branches, when)
            if approximations() != before:
                self.found.problems.append(Problem(TOO_COMPLEX, self.source.span(node.start, node.end)))

    # --- shell

    def statement(self, statement: Statement, branches: list[_Branch], when: Condition) -> None:
        """A shell statement: an `if`/`case` keyword, a case pattern, an assignment, or a command (`test && X=y`)."""
        keyword, _, rest = statement.text.partition(" ")
        rest = rest.strip()
        if keyword in _BRANCHING:
            _branch(keyword, rest, branches, branches[-1].current if branches else when, self.test)
        if keyword in _LEADING and rest:
            self.statement(Statement(rest, statement.start, statement.end), branches, when)
        elif branches and branches[-1].word is not None and (pattern := _PATTERN.match(statement.text)):
            _pattern(branches[-1], pattern["pattern"].strip())
            if pattern["command"].strip():
                self.statement(Statement(pattern["command"].strip(), statement.start, statement.end), branches, when)
        elif keyword not in _BRANCHING and keyword not in _LEADING:
            self.command(statement, branches[-1].current if branches else when)

    def command(self, statement: Statement, when: Condition) -> None:
        """Assignments alone, or after a test they depend on (`test "x$CC" = x && CC=clang`)."""
        parts = re.split(r"\s+(&&|\|\|)\s+", statement.text)
        for index in range(0, len(parts) - 2, 2):
            held = self.test(parts[index])
            when = both(when, held if parts[index + 1] == "&&" else negated(held))
        self.assignments(parts[-1], statement, when)

    def assignments(self, text: str, statement: Statement, when: Condition) -> None:
        """`NAME=value ...` alone sets each variable; before a command, they are that command's own."""
        found: list[tuple[str, str]] = []
        position = 0
        while match := _ASSIGNMENT.match(text, position):
            value, position = _word(text, match.end())
            found.append((match["name"], value))
            while position < len(text) and text[position] in " \t":
                position += 1
        if found and position >= len(text):
            for name, value in found:
                self.assign(name, self.expanded(value, statement), when)

    def assign(self, name: str, items: Iterable[Item], when: Condition, *, append: bool = False) -> None:
        if when:
            self.found.variables.assign(name, items, when, append=append)

    def expanded(self, value: str, statement: Statement) -> list[Item]:
        """The words of a value, `$CFLAGS` references expanded; single quotes expand nothing."""
        origin = self.origin(statement.start, statement.end)
        if value.startswith("'"):
            return [Item(word, ALWAYS, origin) for word in value.strip("'").split()]
        found: list[Item] = []
        for word in value.strip('"').split():
            reference = _REFERENCE.match(word)
            name = reference and (reference["braced"] or reference["bare"])
            items = self.found.variables.get(name) if name else None
            # Where the file does not set it, the variable is configure's input, kept as written.
            rest = negated(either(*(item.when for item in items or ())))
            found += [*(items or ()), *([Item(word, rest, origin)] if rest else [])]
        return found

    def test(self, text: str) -> Condition:
        """The builds a shell test holds in: a compiler-kind test decides the compiler; others are requirements."""
        if not text.strip():
            return requiring(f"the test at {self.where()}")
        atoms = re.split(r"\s+(?:&&|-a)\s+", text.strip())
        if any(re.search(r"\s(?:\|\||-o)\s", atom) for atom in atoms):
            return requiring(text.strip())
        return both(*(_atom(atom) or requiring(_written(atom)) for atom in atoms))

    # --- macros

    def macro(self, macro: Macro, when: Condition) -> None:
        handler = _MACROS.get(macro.name)
        if handler is not None:
            handler(self, macro, when)
        elif macro.name in self.defined:
            self.defined_call(macro, when)
        elif not macro.name.startswith(("AC_LANG_PROGRAM", "AC_LANG_SOURCE", "AC_MSG_", "AS_HELP_STRING")):
            for index, (start, end) in enumerate(macro.arguments):
                self.run(start, end, both(when, requiring(f"{macro.name}() runs its argument {index + 1}")))

    def argument(self, macro: Macro, index: int) -> str:
        if index >= len(macro.arguments):
            return ""
        start, end = macro.arguments[index]
        return self.source.text[start:end]

    def run_argument(self, macro: Macro, index: int, when: Condition) -> None:
        if index < len(macro.arguments) and when:
            self.run(*macro.arguments[index], when)

    def defined_call(self, macro: Macro, when: Condition) -> None:
        if self.depth >= MOST_DEFINED_CALLS:
            reason = f"macros the file defines call each other more than {MOST_DEFINED_CALLS} deep"
            self.found.problems.append(Problem(reason, self.source.span(macro.start, macro.end)))
            return
        self.depth += 1
        try:
            self.run(*self.defined[macro.name], when)
        finally:
            self.depth -= 1

    def define(self, macro: Macro, _when: Condition) -> None:
        if len(macro.arguments) >= 2:
            self.defined[self.argument(macro, 0)] = macro.arguments[1]

    def if_macro(self, macro: Macro, when: Condition) -> None:
        """`AS_IF([test], [then], [test], [then], ..., [else])`."""
        remaining = when
        for index in range(0, len(macro.arguments) - 1, 2):
            held = self.test(self.argument(macro, index))
            self.run_argument(macro, index + 1, both(remaining, held))
            remaining = both(remaining, negated(held))
        if len(macro.arguments) % 2:
            self.run_argument(macro, len(macro.arguments) - 1, remaining)

    def case_macro(self, macro: Macro, when: Condition) -> None:
        """`AS_CASE([word], [pattern], [action], ..., [default])`."""
        word, remaining = self.argument(macro, 0), when
        for index in range(1, len(macro.arguments) - 1, 2):
            held = requiring(f"{word} matches {self.argument(macro, index)}")
            self.run_argument(macro, index + 1, both(remaining, held))
            remaining = both(remaining, negated(held))
        if len(macro.arguments) % 2 == 0:
            self.run_argument(macro, len(macro.arguments) - 1, remaining)

    def option(self, macro: Macro, when: Condition) -> None:
        """`AC_ARG_ENABLE([feature], [help], [if given], [if not given])`, and `AC_ARG_WITH`."""
        kind = "enable" if macro.name == "AC_ARG_ENABLE" else "with"
        given = requiring(f"--{kind}-{self.argument(macro, 0)} is given")
        self.run_argument(macro, 2, both(when, given))
        self.run_argument(macro, 3, both(when, negated(given)))

    def flag_check(self, macro: Macro, when: Condition) -> None:
        """`AX_CHECK_COMPILE_FLAG([flag], [if accepted], [if not])`, and the linker's and preprocessor's."""
        tool = "linker" if "LINK" in macro.name else "compiler"
        accepted = requiring(f"the {tool} accepts {self.argument(macro, 0)}")
        self.run_argument(macro, 1, both(when, accepted))
        self.run_argument(macro, 2, both(when, negated(accepted)))

    def append_flags(self, macro: Macro, when: Condition) -> None:
        """`AX_APPEND_COMPILE_FLAGS` and `gl_WARN_ADD` add each accepted flag; `AX_APPEND_FLAG` adds it always."""
        default = "WARN_CFLAGS" if macro.name == "gl_WARN_ADD" else _FLAGS_OF.get(self.languages[-1], "CFLAGS")
        name = self.argument(macro, 1).strip() or default
        origin = self.origin(macro.start, macro.end)
        for flag in self.argument(macro, 0).split():
            accepted = ALWAYS if macro.name == "AX_APPEND_FLAG" else requiring(f"the compiler accepts {flag}")
            self.assign(name, [Item(flag, ALWAYS, origin)], both(when, accepted), append=True)

    def substitute(self, macro: Macro, when: Condition) -> None:
        name = self.argument(macro, 0).strip()
        self.found.substituted.add(name)
        if len(macro.arguments) > 1:
            statement = Statement(self.argument(macro, 1), macro.start, macro.end)
            self.assign(name, self.expanded(self.argument(macro, 1), statement), when)

    def conditional(self, macro: Macro, when: Condition) -> None:
        """`AM_CONDITIONAL([NAME], [test])`: true where the test holds; an unclear test is the requirement `NAME`."""
        name, written = self.argument(macro, 0).strip(), self.argument(macro, 1)
        atoms = [_atom(atom) for atom in re.split(r"\s+(?:&&|-a)\s+", written.strip())]
        known = [atom for atom in atoms if atom is not None]
        held = both(*known, *([requiring(name)] if len(known) < len(atoms) else []))
        self.found.conditionals[name] = both(when, held)

    def language(self, macro: Macro, _when: Condition) -> None:
        if macro.name == "AC_LANG_POP":
            if len(self.languages) > 1:
                self.languages.pop()
            return
        named = _LANGUAGES.get(self.argument(macro, 0).strip(), "other")
        if macro.name == "AC_LANG":
            self.languages[-1] = named
        else:
            self.languages.append(named)


def _pattern(branch: _Branch, pattern: str) -> None:
    """A case's next pattern: it holds where the word matches it and no earlier one; `*` matches all."""
    held = ALWAYS if pattern == "*" else requiring(f"{branch.word} matches {pattern}")
    branch.current = both(branch.remaining, held)
    branch.remaining = both(branch.remaining, negated(held))


def _branch(
    keyword: str, rest: str, branches: list[_Branch], current: Condition, test: Callable[[str], Condition]
) -> None:
    """Follow an `if`, `elif`, `else`, `fi`, `case` or `esac`."""
    if keyword == "if":
        held = test(rest)
        branches.append(_Branch(current, both(current, negated(held)), both(current, held)))
    elif keyword == "case":
        branches.append(_Branch(current, current, NEVER, word=rest.removesuffix(" in").strip()))
    elif not branches:
        return
    elif keyword == "elif":
        held = test(rest)
        branches[-1].current = both(branches[-1].remaining, held)
        branches[-1].remaining = both(branches[-1].remaining, negated(held))
    elif keyword == "else":
        branches[-1].current, branches[-1].remaining = branches[-1].remaining, NEVER
    elif keyword in ("fi", "esac"):
        branches.pop()


def _word(text: str, start: int) -> tuple[str, int]:
    """The shell word at `start` (quoted, or up to white space), and where it ends."""
    position, quote = start, ""
    while position < len(text):
        character = text[position]
        if quote:
            quote = "" if character == quote and text[position - 1] != "\\" else quote
        elif character in "\"'":
            quote = character
        elif character in " \t":
            break
        position += 1
    return text[start:position], position


def _written(atom: str) -> str:
    return re.sub(r"^test\s+", "", atom.strip()).strip()


def _atom(atom: str) -> Condition | None:
    """The builds a test of the compiler's kind holds in (`test "x$GCC" = xyes`); None for any other test."""
    match = _GCC_TEST.match(_written(atom).removeprefix("!").strip())
    if match is None:
        return None
    gcc = only("compilers", GCC_LIKE)
    negative = (match[1] == "!=") != _written(atom).startswith("!")
    return negated(gcc) if negative else gcc


type _Handler = Callable[[_Evaluation, Macro, Condition], None]
_MACROS: dict[str, _Handler] = {
    **dict.fromkeys(_DEFINITIONS, _Evaluation.define),
    "AS_IF": _Evaluation.if_macro,
    "AS_CASE": _Evaluation.case_macro,
    **dict.fromkeys(("AC_ARG_ENABLE", "AC_ARG_WITH"), _Evaluation.option),
    **dict.fromkeys(
        ("AX_CHECK_COMPILE_FLAG", "AX_CHECK_LINK_FLAG", "AX_CHECK_PREPROC_FLAG", "CC_CHECK_CFLAG"),
        _Evaluation.flag_check,
    ),
    **dict.fromkeys(("AX_APPEND_COMPILE_FLAGS", "AX_APPEND_FLAG", "gl_WARN_ADD"), _Evaluation.append_flags),
    "AC_SUBST": _Evaluation.substitute,
    "AM_CONDITIONAL": _Evaluation.conditional,
    **dict.fromkeys(("AC_LANG", "AC_LANG_PUSH", "AC_LANG_POP"), _Evaluation.language),
}


__all__ = ["MOST_DEFINED_CALLS", "Configure", "evaluate"]
