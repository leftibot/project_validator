"""Make: the recipes `make [target ...]` runs, prerequisites first.

Recipe variables are expanded from the makefile's and command line's assignments; a recipe whose program is still a
variable is unknown. Includes are followed and pattern rules (`%:`, `lint-%:`) matched; a goal with no rule is
unknown. In a directory CMake configured in place (`cmake .`), make builds its CMake targets.

The `make_syntax` tree is evaluated in order, each line in its builds (a `Condition`). Conditionals the makefile and
command line decide take their branch. Platform tests (`ifeq ($(OS),Windows_NT)`) read each branch on its platforms;
other environment tests (`ifdef DEBUG`) read each branch behind a requirement, so CI is not narrowed by a guess.
Variables and recipe lines set in branches hold in those builds; a job follows those that may hold on its runner
(`facts.expansion.Only`).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from project_validator import policy_tables
from project_validator.build_systems import make_syntax
from project_validator.core import Context
from project_validator.facts import Command, Origin, Unknown, resolved, whole_environment
from project_validator.facts.arguments import positional, program
from project_validator.facts.conditions import (
    ALWAYS,
    MOST_CHOICES,
    NEVER,
    Choices,
    Condition,
    assigned,
    both,
    combined,
    either,
    negated,
    only,
    requiring,
)
from project_validator.facts.exit_status import POSIX
from project_validator.facts.expansion import CommandExpander, Expansion, Only, Script, found_at, inside, joined
from project_validator.includes import Chain, Refused, follow
from project_validator.limits import MAKE_INCLUDES
from project_validator.parsing import ParseError, Span
from project_validator.templates import Reference, Syntax

MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
# Targets of every Automake makefile, whose recipes are the project's build and tests.
AUTOMAKE_TARGETS = frozenset(policy_tables.load("automake")["targets"]["standard"])
# Standard target -> the `-local` hooks it runs where Makefile.am defines them (`policy/automake.toml`).
AUTOMAKE_HOOKS: Mapping[str, list[str]] = policy_tables.load("automake")["hooks"]
_PROGRAMS = frozenset({"make", "gmake", "mingw32-make"})
_RECURSIVE_MAKE = re.compile(r"\$[({]MAKE[)}]")
# Stands in for `$$` (a literal `$` for the shell) while references are expanded.
_ESCAPED_DOLLAR = "\0"
# A variable reference, which make substitutes before the shell splits the line.
VARIABLE = re.compile(r"\$(?:\([^()]*\)|\{[^{}]*\}|[^({$\s])")


@dataclass(frozen=True, slots=True)
class Step:
    """A line of a recipe: where it is written, its text, and the builds it is read in."""

    span: Span
    text: str
    when: Condition = ALWAYS


@dataclass(slots=True)
class Rule:
    """A target's prerequisites and recipe, each in the builds it is written in."""

    prerequisites: Choices[str] = field(default_factory=list)
    recipe: list[Step] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Setting:
    """A variable's value, and whether it is `settled` (the environment cannot change it). make's defaults, `?=`, and
    `+=` onto an unset variable give way to the environment."""

    text: str
    settled: bool = True


type Variables = dict[str, Choices[Setting]]


# Variables make itself defines.
_DEFAULTS = {
    "CC": "cc",
    "CXX": "g++",
    "CPP": "$(CC) -E",
    "AR": "ar",
    "AS": "as",
    "LD": "ld",
    "RM": "rm -f",
    "FC": "f77",
}


def _built_in() -> Variables:
    return {name: [(Setting(value, settled=False), ALWAYS)] for name, value in _DEFAULTS.items()}


# Variables a CI runner sets, not the job (upstream #361): a test on one is a requirement. All CI services set CI.
_RUNNER_VARIABLES = re.compile(
    r"(?:GITHUB|RUNNER|GITLAB|CI|TRAVIS|CIRCLE|APPVEYOR|CIRRUS|BUILDKITE|DRONE|BITBUCKET|AGENT|BUILD|SYSTEM)_\w*"
    r"|OS|HOME|PATH|USER|PWD|TMPDIR|LANG|TERM|HOSTNAME"
)
_CI = {"CI": "true"}


def _environment(environment: Mapping[str, str]) -> Variables:
    """What a job's `environment` settles: its variables, CI, and make's defaults it leaves alone."""
    return {name: [(Setting(value), ALWAYS)] for name, value in {**_DEFAULTS, **_CI, **environment}.items()}


@dataclass(slots=True)
class Makefile:
    rules: dict[str, Rule] = field(default_factory=dict)
    default: str | None = None
    variables: Variables = field(default_factory=_built_in)
    includes: list[str] = field(default_factory=list)
    # Target-specific assignments (`usan: CFLAGS = -fsanitize=undefined`), each with its builds.
    targeted: list[tuple[tuple[str, ...], make_syntax.Assignment, Condition]] = field(default_factory=list)
    # Why includes were not followed (a cycle, too deep), reported as unknown where make runs.
    problems: list[str] = field(default_factory=list)
    # What make rejects in each file read (the makefile, its includes; #855), by path; the makefile's own only when
    # read with its include chain.
    errors: list[tuple[str, ParseError]] = field(default_factory=list)


# `$(NAME)` or `${NAME}`; `VARIABLE` is anything make substitutes.
_REFERENCE = Syntax(re.compile(r"\$(?:\((?P<name>[A-Za-z_][\w.-]*)\)|\{(?P<name_brace>[A-Za-z_][\w.-]*)\})"))


type _Lookup = Callable[[Reference], Choices[str] | None]


def _lookup(variables: Variables, *, settled: bool = False) -> _Lookup:
    """The values of `variables`, each in its builds (only `settled` ones, if asked); elsewhere a reference stays as
    written."""

    def values(reference: Reference) -> Choices[str] | None:
        found = [
            (setting.text, when)
            for setting, when in variables.get(reference.name, ())
            if setting.settled or not settled
        ]
        if not found:
            return None
        rest = negated(either(*(when for _, when in found)))
        return [*found, *([(reference.written, rest)] if rest else [])]

    return values


def _expanded(text: str, lookup: _Lookup, inside: frozenset[str] = frozenset()) -> Choices[str]:
    """The texts `text` takes, each with its builds, references expanded recursively (computed names like
    `$(verbose_$(V))` too). Self-references stay as written: make rejects them, and expanding would not end."""
    parts: list[Choices[str]] = []
    names = set(inside)
    for part in _REFERENCE.parse(text).parts:
        if isinstance(part, str):
            parts.append([(part, ALWAYS)])
        elif part.name in inside or (values := lookup(part)) is None:
            parts.append([(part.written, ALWAYS)])
        else:
            names.add(part.name)
            parts.append(_within(values, lookup, inside | {part.name}))
    joined = [(_called("".join(chosen)), when) for chosen, when in combined(*parts)]
    # Each substituting pass guards more names, so this terminates.
    return joined if names == inside else _within(joined, lookup, frozenset(names))


def _within(values: Choices[str], lookup: _Lookup, inside: frozenset[str]) -> Choices[str]:
    """Each of `values` expanded (see `_expanded`), in the builds of both."""
    expanded = (
        (new, held)
        for value, when in values
        for new, other in _expanded(value, lookup, inside)
        if (held := both(when, other))
    )
    return list(expanded)[:MOST_CHOICES]


# A text function call with no references left: `$(filter %.c,a.c b.h)`.
_FUNCTION = re.compile(
    r"\$\((?P<name>filter|filter-out|findstring|strip|addprefix|addsuffix|subst|patsubst|if|or|and)"
    r" (?P<arguments>[^$()]*)\)"
)


def _if(arguments: list[str]) -> str:
    """`$(if condition,then[,else])`: `then` where the condition is not empty (once stripped), else `else`."""
    condition, then, otherwise = (*arguments, "", "")[:3]
    return then if condition.strip() else otherwise


def _and(arguments: list[str]) -> str:
    """`$(and a,b,...)`: the last argument when none is empty (once stripped), else empty."""
    return arguments[-1] if all(argument.strip() for argument in arguments) else ""


# make's conditional functions (upstream #361); `or` gives its first non-empty argument.
_CONDITIONALS: dict[str, Callable[[list[str]], str]] = {
    "if": _if,
    "or": lambda arguments: next((argument for argument in arguments if argument.strip()), ""),
    "and": _and,
}


def _called(text: str) -> str:
    """`text` with each text function whose arguments are known replaced by its result, innermost first."""
    while (found := _FUNCTION.search(text)) is not None:
        text = text[: found.start()] + _result(found["name"], found["arguments"]) + text[found.end() :]
    return text


def _result(name: str, arguments: str) -> str:
    """What `$(name arguments)` gives, for `strip`, `findstring`, `filter`, `filter-out`, `addprefix`, `addsuffix`,
    `subst`, `patsubst` and `_CONDITIONALS`, as make defines them."""
    if name == "strip":
        return " ".join(arguments.split())
    if name in _CONDITIONALS:
        return _CONDITIONALS[name](arguments.split(","))
    if name in ("subst", "patsubst"):
        found, _, rest = arguments.partition(",")
        replacement, _, text = rest.partition(",")
        if name == "subst":
            return text.replace(found, replacement)
        return " ".join(_substituted(word, found, replacement) for word in text.split())
    first, _, second = arguments.partition(",")
    if name == "addprefix":
        return " ".join(first + word for word in second.split())
    if name == "addsuffix":
        return " ".join(word + first for word in second.split())
    if name == "findstring":
        return first if first in second else ""
    patterns = first.split()
    return " ".join(word for word in second.split() if any(map(_matches(word), patterns)) == (name == "filter"))


def _substituted(word: str, pattern: str, replacement: str) -> str:
    """A word after `patsubst`: the replacement with the matched stem, or the word if the pattern does not match."""
    if (stem := _stem(word, pattern)) is None:
        return word
    return replacement.replace("%", stem, 1) if "%" in pattern else replacement


def _stem(word: str, pattern: str) -> str | None:
    """What a `%` pattern's `%` matches in `word` (`a` of `a.c` and `%.c`; "" for a pattern without `%` that is the
    word); None if the pattern does not match."""
    prefix, percent, suffix = pattern.partition("%")
    if not percent:
        return "" if word == pattern else None
    if len(word) < len(prefix) + len(suffix) or not (word.startswith(prefix) and word.endswith(suffix)):
        return None
    return word[len(prefix) : len(word) - len(suffix)]


def _matches(word: str) -> Callable[[str], bool]:
    return lambda pattern: _stem(word, pattern) is not None


def _choices(text: str, lookup: _Lookup) -> Choices[str]:
    """`text` expanded per build (see `_expanded`); builds giving the same text are one choice."""
    merged: dict[str, Condition] = {}
    for value, when in _expanded(text, lookup):
        merged[value] = either(merged.get(value, NEVER), when)
    return list(merged.items())


# Why a recipe line written after `-` cannot fail make.
_IGNORED = "make ignores its failure (-)"


def _recipe_line(line: str) -> str:
    """A recipe line as written, with its prefixes (`@`, `-`, `+`), read later."""
    return _RECURSIVE_MAKE.sub("make", line)


@dataclass(frozen=True)
class Includes:
    """Where a makefile's includes are read: the project's files (`exists`, `read`), found from `directory`, make's."""

    directory: str
    exists: Callable[[str], bool]
    read: Callable[[str], str]


class _Evaluation:
    """A walk over a makefile's tree in order, each line in the builds `when` names. Command-line `overrides` win
    unless the makefile says `override`; recipe lines go to the preceding rule; conditionals as `_Test` says; an
    included file is read in place (#816) along the `chain` of files including it."""

    def __init__(
        self,
        overrides: Mapping[str, str],
        environment: Mapping[str, str] | None = None,
        includes: Includes | None = None,
        chain: Chain | None = None,
    ) -> None:
        self.makefile = Makefile()
        self.includes, self.chain = includes, chain
        if environment is not None:
            self.makefile.variables.update(_environment(environment))
        self.makefile.variables.update({name: [(Setting(value), ALWAYS)] for name, value in overrides.items()})
        # With the job's environment known, unset variables are empty (see `_Test`).
        self.settles = environment is not None
        self.overrides = frozenset(overrides)
        self.current: list[Rule] = []
        self.when = ALWAYS

    def nodes(self, nodes: Sequence[make_syntax.Node]) -> None:
        for node in nodes:
            self.node(node)

    def node(self, node: make_syntax.Node) -> None:
        if isinstance(node, make_syntax.RecipeLine):
            for rule in self.current:
                rule.recipe.append(Step(node.span, _recipe_line(node.text), self.when))
        elif isinstance(node, make_syntax.Assignment):
            self.assign(node)
        elif isinstance(node, make_syntax.Include):
            self.include(node)
        elif isinstance(node, make_syntax.Rule):
            self.rule(node)
        elif isinstance(node, make_syntax.Conditional):
            self.conditional(node)
        else:
            self.current = []  # any other line ends the recipe before it
            if isinstance(node, make_syntax.TargetAssignment):
                targets = tuple(name for target in node.targets for name in self._names(target))
                self.makefile.targeted.append((targets, node.assignment, self.when))

    def assign(self, node: make_syntax.Assignment) -> None:
        """Set the variable in the assignment's builds; `!=` has no known value, except `echo`'s words (`echo *.sh`)."""
        variables = self.makefile.variables
        if node.name in self.overrides and not node.override:
            return
        if node.how == "!=":
            if (echoed := _ECHOED.fullmatch(node.value)) is not None:
                variables[node.name] = assigned(variables.get(node.name), [(Setting(echoed[1]), ALWAYS)], self.when)
            return
        old = variables.get(node.name, [])
        unset = both(self.when, negated(either(*(when for _, when in old))))
        # With the job's environment known, unset means unset, so `?=` and `+=` settle the variable.
        if node.how == "?=":
            variables[node.name] = list(old)
            if unset:
                variables[node.name].append((Setting(node.value, settled=self.settles), unset))
        elif node.how == "+=":
            appended = [(Setting(f"{setting.text} {node.value}", setting.settled), when) for setting, when in old]
            variables[node.name] = assigned(old, appended, self.when)
            if unset:
                variables[node.name].append((Setting(node.value, settled=self.settles), unset))
        else:
            variables[node.name] = assigned(old, [(Setting(node.value), ALWAYS)], self.when)

    def rule(self, node: make_syntax.Rule) -> None:
        makefile = self.makefile
        targets = [name for target in node.targets for name in self._names(target)]
        self.current = [makefile.rules.setdefault(target, Rule()) for target in targets]
        for rule in self.current:
            rule.prerequisites += [
                (name, self.when) for prerequisite in node.prerequisites for name in self._names(prerequisite)
            ]
            if node.recipe:
                rule.recipe.append(Step(node.span, _recipe_line(node.recipe), self.when))
        if makefile.default is None:
            makefile.default = next((target for target in targets if not target.startswith(".")), None)

    def _names(self, target: str) -> list[str]:
        """The rules a target or prerequisite names, expanded with the variables set so far (as make does when reading
        rules), in any build; as written if a reference is left."""
        if "$" not in target:
            return [target]
        expanded = _Test(self.makefile.variables).expanded(target)
        names = list(dict.fromkeys(word for value, _ in expanded for word in value.split()))
        return names if names and not any("$" in name for name in names) else [target]

    def conditional(self, node: make_syntax.Conditional) -> None:
        """Each branch, in the builds where it and no earlier branch holds; the `else` where none holds."""
        remaining = self.when
        for branch in node.branches:
            holds = _Test(self.makefile.variables, settles=self.settles).holds(branch)
            self.within(both(remaining, holds), branch.body)
            remaining = both(remaining, negated(holds))
        self.within(remaining, node.otherwise or ())

    def include(self, node: make_syntax.Include) -> None:
        """Note the files an include names, and read each where it is, in the builds that name it."""
        for files, when in _choices(node.files, _lookup(self.makefile.variables)):
            self.makefile.includes += files.split()
            if self.includes is None or self.chain is None or not (held := both(self.when, when)):
                continue
            for name in files.split():
                path = joined(self.includes.directory, name)
                found = follow(self.chain, path, MAKE_INCLUDES, self.includes.exists)
                if isinstance(found, Refused):
                    # A missing one is skipped silently: generated `-include deps.d` files are common.
                    self.makefile.problems += [] if found.missing else [found.reason]
                    continue
                outer, self.chain = self.chain, found
                self.within(held, self.parsed(self.includes.read(found.paths[-1])))
                self.chain, self.current = outer, []  # the file's end ends its last recipe

    def parsed(self, text: str) -> Sequence[make_syntax.Node]:
        """The statements of the text of the chain's last file, with what make rejects in it noted."""
        tree = make_syntax.parse(text)
        if self.chain is not None:
            self.makefile.errors += [(self.chain.paths[-1], error) for error in tree.errors]
        return tree.nodes

    def within(self, when: Condition, nodes: Sequence[make_syntax.Node]) -> None:
        if not when:
            return  # a branch that holds in no build is not read
        outer, self.when = self.when, when
        self.nodes(nodes)
        self.when = outer


# A shell command printing its words: `echo *.sh`.
_ECHOED = re.compile(r"echo\s+([\w.*?/\[\] -]+)")


class _Test:
    """Where a conditional's test holds, from settled `variables`. Anything unsettled holds behind a requirement, or
    on its platforms when it tests the platform (`_platform`)."""

    def __init__(self, variables: Variables, *, settles: bool = False) -> None:
        self.variables = variables
        self.settled = _lookup(variables, settled=True)
        self.settles = settles

    def empty(self, name: str) -> bool:
        """Whether an unset variable is empty: yes with the job's environment known, except runner variables."""
        return self.settles and not _RUNNER_VARIABLES.fullmatch(name)

    def lookup(self, reference: Reference) -> Choices[str] | None:
        found = self.settled(reference)
        return [("", ALWAYS)] if found is None and self.empty(reference.name) else found

    def holds(self, branch: make_syntax.Branch) -> Condition:
        positive = branch.test in ("ifdef", "ifeq")
        held = self.defined(branch.arguments.strip()) if branch.test in ("ifdef", "ifndef") else self.equal(branch)
        return held if positive else negated(held)

    def defined(self, written: str) -> Condition:
        """Where the variable `written` names is non-empty (unexpanded, as make checks it)."""
        found: list[Condition] = []
        for name, when in self.expanded(written):
            settled = [(setting, held) for setting, held in self.variables.get(name, ()) if setting.settled]
            decided = either(*(held for _, held in settled))
            nonempty = either(*(held for setting, held in settled if setting.text.strip()))
            unknown = NEVER if self.empty(name) else both(negated(decided), requiring(f"defined {name}"))
            found.append(both(when, either(nonempty, unknown)))
        return either(*found)

    def equal(self, branch: make_syntax.Branch) -> Condition:
        compared = _compared(branch.arguments)
        if compared is None:
            return requiring(branch.arguments.strip())
        left, right = (self.expanded(side) for side in compared)
        return either(*(both(when, _equal(*sides)) for sides, when in combined(left, right)))

    def expanded(self, text: str) -> Choices[str]:
        """`text` expanded per build, `$$` kept apart (`_ESCAPED_DOLLAR`), and stripped."""
        return [(value.strip(), when) for value, when in _choices(text.replace("$$", _ESCAPED_DOLLAR), self.lookup)]


# What configure substitutes (`@DEBUG_TRUE@`, Automake's `if DEBUG`): not known until it runs (#845).
_CONFIGURED = re.compile(r"@\w+@")


def _equal(left: str, right: str) -> Condition:
    """Where two expanded texts are equal: every build or none, if neither has an unexpanded reference or a configure
    substitution."""
    if not any(pattern.search(side) for pattern in (VARIABLE, _CONFIGURED) for side in (left, right)):
        return ALWAYS if left == right else NEVER
    platform = _platform(left, right)
    return platform if platform is not None else requiring(f"{left} == {right}")


# `$(shell uname -s)`; its Windows outputs are MSYS2's, Cygwin's and MinGW's.
_UNAME = re.compile(r"\$[({]shell\s+uname(?:\s+-s)?\s*[)}]")
_UNAME_PLATFORMS = {"Linux": "linux", "Darwin": "macos"}
_WINDOWS_UNAME = ("MINGW", "MSYS", "CYGWIN")


def _platform(left: str, right: str) -> Condition | None:
    """Where a platform test holds: `$(OS)` (Windows_NT on Windows, else empty) or `$(shell uname -s)` against plain
    text; None for other comparisons."""
    for probe, text in ((left, right), (right, left)):
        if VARIABLE.search(text):
            continue
        if probe in ("$(OS)", "${OS}") and text in ("Windows_NT", ""):
            windows = only("platforms", ["windows"])
            return windows if text else negated(windows)
        if _UNAME.fullmatch(probe):
            if text.startswith(_WINDOWS_UNAME):
                return only("platforms", ["windows"])
            return only("platforms", [_UNAME_PLATFORMS[text]]) if text in _UNAME_PLATFORMS else None
    return None


_QUOTED_PAIR = re.compile(r"""^(?P<q1>["'])(?P<left>.*?)(?P=q1)\s+(?P<q2>["'])(?P<right>.*?)(?P=q2)$""")


def _compared(arguments: str) -> tuple[str, str] | None:
    """The two sides `ifeq` compares: `(a,b)`, split at the comma outside parentheses, or `"a" "b"`."""
    arguments = arguments.strip()
    if (quoted := _QUOTED_PAIR.match(arguments)) is not None:
        return quoted["left"], quoted["right"]
    if not (arguments.startswith("(") and arguments.endswith(")")):
        return None
    inner, depth = arguments[1:-1], 0
    for index, character in enumerate(inner):
        depth += {"(": 1, "{": 1, ")": -1, "}": -1}.get(character, 0)
        if character == "," and depth == 0:
            return inner[:index], inner[index + 1 :]
    return None


def parse_makefile(
    text: str,
    overrides: Mapping[str, str] | None = None,
    environment: Mapping[str, str] | None = None,
    *,
    includes: Includes | None = None,
    chain: Chain | None = None,
) -> Makefile:
    """A makefile's rules, variables, includes and default goal, read with command-line `overrides` and the job's
    `environment` when known; with `includes`, what each included file holds, read in place along `chain`."""
    evaluation = _Evaluation(overrides or {}, environment, includes, chain)
    evaluation.nodes(evaluation.parsed(text))
    return evaluation.makefile


def values(makefile: Makefile, text: str) -> Choices[str]:
    """The texts `text` takes, expanded with the makefile's final variables; unset references stay as written."""
    return _choices(text, _lookup(makefile.variables))


def _rule(makefile: Makefile, target: str) -> tuple[Rule, str] | None:
    """The rule that builds `target` and its stem: an explicit rule, else the first matching pattern rule."""
    if (rule := makefile.rules.get(target)) is not None:
        return rule, ""
    for pattern, rule in makefile.rules.items():
        # A pattern rule's stem is never empty.
        if "%" in pattern and (stem := _stem(target, pattern)):
            return rule, stem
    return None


def _recipes(
    makefile: Makefile,
    path: str,
    target: str,
    visited: set[str],
    when: Condition = ALWAYS,
    directory: str | None = None,
) -> Iterator[Expansion]:
    """The recipe lines `target` runs in `when`, after its prerequisites', once per expanded text and its builds, in
    `directory` (`-C`)."""
    if target in visited or (found := _rule(makefile, target)) is None:
        return
    visited.add(target)
    rule, stem = found
    for prerequisite, written in rule.prerequisites:
        if held := both(when, written):
            yield from _recipes(makefile, path, prerequisite.replace("%", stem), visited, held, directory)
    yield from _steps(makefile, path, rule, target, stem, when, directory)


def _steps(
    makefile: Makefile, path: str, rule: Rule, target: str, stem: str, when: Condition, directory: str | None
) -> Iterator[Expansion]:
    """The recipe lines of `rule` building `target` (`$@`, stem `$*`) in `when`."""
    lookup = _lookup(makefile.variables)
    for step in rule.recipe:
        origin = Origin(path=path, at=(target,), span=step.span)
        # A variable may hold the recipe's prefixes (`Q = @`, then `$(Q)$(CC) …`).
        # `$$` is a `$` the shell sees, never a reference.
        line = step.text.replace("$$", _ESCAPED_DOLLAR).replace("$@", target).replace("$*", stem)
        yield from _step(_choices(line, lookup), origin, both(when, step.when), directory)


def _step(texts: Choices[str], origin: Origin, when: Condition, directory: str | None = None) -> Iterator[Expansion]:
    """A recipe line in `when`, as a shell script per text; one unknown for all if its program is still a variable."""
    unknown: Unknown | None = None
    unknown_in = NEVER
    for expanded, chosen in texts:
        if held := both(when, chosen):
            recipe = _recipe(expanded, origin, directory)
            if isinstance(recipe, Script):
                yield _only(recipe, held)
                continue
            unknown, unknown_in = unknown or recipe, either(unknown_in, held)
    if unknown is not None:
        yield _only(unknown, unknown_in)


def _only(expansion: Script | Unknown, when: Condition) -> Expansion:
    return expansion if when == ALWAYS else Only(expansion, when)


# make's own `eval` function: it defines what its argument says, and expands to nothing.
_EVAL = re.compile(r"\$(?P<open>[({])eval\s")


def _closing(text: str, start: int, opener: str) -> int | None:
    """Where the bracket closes that `opener` opened just before `start`, nested ones skipped; None if it never
    does."""
    closer = {"(": ")", "{": "}"}[opener]
    depth = 1
    for position in range(start, len(text)):
        depth += (text[position] == opener) - (text[position] == closer)
        if depth == 0:
            return position
    return None


def _without_eval(text: str) -> str:
    """`text` without its `$(eval …)` calls, which give the shell nothing to run (upstream #743); what they assign
    is state of the running make, not followed. A call never closed stays as written."""
    while (found := _EVAL.search(text)) and (end := _closing(text, found.end(), found["open"])) is not None:
        text = text[: found.start()] + text[end + 1 :]
    return text


def _recipe(expanded: str, origin: Origin, directory: str | None = None) -> Script | Unknown:
    """An expanded recipe line: its shell script, or unknown if its program is still a variable. A variable only in
    the program's directory (`$(HOME)/go/bin/x`, upstream #486) still names it."""
    expanded = _without_eval(expanded)
    unprefixed = expanded.lstrip("@-+ ")
    text = unprefixed.replace(_ESCAPED_DOLLAR, "$")
    ignored = _IGNORED if "-" in expanded[: len(expanded) - len(unprefixed)] else ""
    name = program(tuple(text.split()))
    if (variable := _REFERENCE.parse(name).leading) is not None:
        return Unknown(
            origin=origin,
            subject=f"the recipe {text!r}",
            reason=f"its program is the variable {variable.name}, which neither the makefile nor the command line sets",
        )
    # Each recipe line is its own `sh -c` script.
    return Script(text=text, origin=origin, directory=directory, opaque=VARIABLE, shell=POSIX, advisory=ignored)


# GNU make's options that take a value (the next word, or joined: `-Cbuild`, `-Iinclude`).
_OPTIONS = frozenset(
    {"-C", "--directory", "-f", "--file", "--makefile", "-I", "--include-dir", "-o", "--old-file", "--assume-old"}
    | {"-W", "--what-if", "--new-file", "--assume-new", "-E", "--eval"}
)
_JOINED = ("-C", "-f", "-I", "-o", "-W", "-E")
# Options whose value is optional: they take the next word only when it is a number (`make -j check`).
_NUMBERED = frozenset({"-j", "--jobs", "-l", "--load-average", "--max-load"})
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def make_words(command: Command) -> tuple[list[str], dict[str, str]] | None:
    """A make command's goals and assignments, and the values of `_OPTIONS`; None for other commands (#848). `-j`
    and `-l` take the next word only when it is a number: `make -j check` makes check."""
    argv = resolved(command)
    if not argv or program(argv) not in _PROGRAMS:
        return None
    split = [part for word in argv for part in _joined_value(word)]
    kept = (word for at, word in enumerate(split) if not (split[at - 1] in _NUMBERED and _NUMBER.fullmatch(word)))
    return positional(tuple(kept), _OPTIONS)


def _joined_value(word: str) -> tuple[str, ...]:
    """`-Cbuild` as `-C build`; any other word as it is."""
    return (word[:2], word[2:]) if word.startswith(_JOINED) and len(word) > 2 else (word,)


def _directory(command: Command, options: dict[str, str]) -> str:
    """Where make runs: `-C` is relative to the directory the command runs in."""
    return joined(command.directory, options.get("-C") or options.get("--directory") or ".")


def _makefile(context: Context, directory: str, options: dict[str, str]) -> str | None:
    named = options.get("-f") or options.get("--file")
    return found_at(context, directory, [named] if named else MAKEFILES)


def make_goals(command: Command) -> tuple[str, list[str]] | None:
    """Where a make command runs and its goals (none for the default); None for other commands."""
    if (found := make_words(command)) is None:
        return None
    words, options = found
    return _directory(command, options), [word for word in words if "=" not in word]


def _make_targets(command: Command, context: Context) -> Iterator[Expansion] | None:
    """`make`, `make check`, `make -C build test`: the recipes of the targets, after their prerequisites'."""
    if (parsed := make_words(command)) is None:
        return None
    words, options = parsed
    if not inside(context, directory := _directory(command, options)):
        return None  # a generated build tree or another checkout
    goals = [word for word in words if "=" not in word]
    # Command-line assignments, and MAKECMDGOALS as written.
    assigned = {found["name"]: found["value"] for word in words if (found := make_syntax.ASSIGNMENT.match(word))}
    overrides = {"MAKECMDGOALS": " ".join(goals), **assigned}
    environment = command.env if whole_environment(command) else None
    # Recipes run where `-C` moves make.
    moved = directory if directory != posixpath.normpath(command.directory or ".") else None
    if (path := _makefile(context, directory, options)) is not None:
        makefile = _read(context, path, overrides, environment)
        named = goals or ([makefile.default] if makefile.default else [])
        return _goals(makefile, path, named, command, _checked_in(context, directory, named), directory=moved)
    if (automake := _automake(context, directory)) is not None:
        makefile = _read(context, automake, overrides, environment)
        # A bare `make` makes `all`, Automake's default goal.
        goals = goals or ["all"]
        return _goals(makefile, automake, goals, command, AUTOMAKE_TARGETS, directory=moved, hooks=AUTOMAKE_HOOKS)
    return _configured_by_cmake(command, context, directory, goals)


def _checked_in(context: Context, directory: str, goals: list[str]) -> frozenset[str]:
    """The goals naming a checked-in file at or below `directory` (redis's `make commands.def`, which `.DEFAULT:` hands
    to src/): making one regenerates it, so a goal without a rule is not unknown (ground-truth rule, 2026-12-07)."""
    named = {goal for goal in goals if "." in posixpath.basename(goal)}
    if not named:
        return frozenset()
    below = "" if directory in ("", ".") else f"{directory.rstrip('/')}/"
    return frozenset(
        goal
        for goal in named
        for found in context.tracked_files
        if found.startswith(below) and (found == joined(directory, goal) or found.endswith(f"/{goal}"))
    )


def _automake(context: Context, directory: str) -> str | None:
    """The Makefile.am behind `directory`'s makefile, unless CMake configures it in place."""
    if context.project.exists(joined(directory, "CMakeLists.txt")):
        return None
    return found_at(context, directory, ["Makefile.am"])


# An Automake conditional (`if DEBUG`, `if !DEBUG`); Automake prefixes its lines with `@DEBUG_TRUE@`, which
# configure empties where it holds and no make variable decides.
_AUTOMAKE_CONDITIONAL = re.compile(r"^if[ \t]+(!?)[ \t]*(\w+)[ \t]*$", re.MULTILINE)


# An Automake silent-rules prefix (`$(AM_V_GEN)`).
_SILENT_RULES = re.compile(r"\$\((AM_V_\w+)\)")


def _as_written_by_automake(text: str) -> str:
    """A Makefile.am as make reads Automake's output: conditionals become substitution tests, and silent-rule prefixes
    are defined empty after the text, so line numbers hold."""
    conditionals = _AUTOMAKE_CONDITIONAL.sub(lambda match: f"if{'n' if match[1] else ''}eq (@{match[2]}_TRUE@,)", text)
    silent = "".join(f"\n{name} =" for name in dict.fromkeys(_SILENT_RULES.findall(text)))
    return f"{conditionals}{silent}\n" if silent else conditionals


def read_makefile(context: Context, path: str) -> Makefile:
    """The makefile at `path` with its includes, read with an empty command line and an unknown environment."""
    return _read(context, path, {}, None)


def _read(context: Context, path: str, overrides: Mapping[str, str], environment: Mapping[str, str] | None) -> Makefile:
    """The makefile at `path` with the project's makefiles it includes, each read where it is included, in the job's
    `environment` when complete (see `whole_environment`)."""
    text = context.project.read_text(path)
    automake = posixpath.basename(path) == "Makefile.am"
    includes = Includes(posixpath.dirname(path), context.project.exists, context.project.read_text)
    written = _as_written_by_automake(text) if automake else text
    return parse_makefile(written, overrides, environment, includes=includes, chain=Chain.start(path))


# Targets PostgreSQL's PGXS defines for an extension (policy/make.toml, #864).
_PGXS_TARGETS = frozenset(policy_tables.load("make")["pgxs"]["targets"])


def _from_pgxs(makefile: Makefile, goal: str) -> bool:
    """Whether PGXS, included by the makefile, defines `goal`."""
    return goal in _PGXS_TARGETS and any("--pgxs" in word for word in makefile.includes)


def _goals(
    makefile: Makefile,
    path: str,
    goals: list[str],
    command: Command,
    generated: frozenset[str] = frozenset(),
    directory: str | None = None,
    hooks: Mapping[str, list[str]] | None = None,
) -> Iterator[Expansion]:
    """The recipes of `goals`; a goal with no rule is unknown, unless generated makefiles define it (Automake, PGXS),
    where it runs the `hooks` of it the makefile defines (Automake's `check-local`)."""
    for problem in dict.fromkeys(makefile.problems):
        yield Unknown(origin=command.origin, subject=f"the includes of {path}", reason=problem)
    visited: set[str] = set()
    for goal in goals:
        if _rule(makefile, goal) is None and (goal in generated or _from_pgxs(makefile, goal)):
            for hook in (hooks or {}).get(goal, ()):  # a hook the makefile does not define runs nothing
                yield from _recipes(makefile, path, hook, visited, directory=directory)
            continue
        if _rule(makefile, goal) is None and (default := makefile.rules.get(".DEFAULT")) is not None:
            # make runs `.DEFAULT`'s recipe for a goal no rule builds (redis hands `make valgrind` to src/).
            yield from _steps(makefile, path, default, goal, "", ALWAYS, directory)
            continue
        if _rule(makefile, goal) is None:
            reason = "no rule of the makefile (or of the makefiles it includes) builds it"
            yield Unknown(origin=command.origin, subject=f"the make target {goal}", reason=reason)
            continue
        yield from _recipes(makefile, path, goal, visited, directory=directory)


def _configured_by_cmake(command: Command, context: Context, directory: str, goals: list[str]) -> Iterator[Expansion]:
    """Without a makefile, make in a directory CMake configures in place (`cmake .`) builds its CMake targets;
    elsewhere it is unknown."""
    lists = joined(directory, "CMakeLists.txt")
    if not context.project.exists(lists):
        yield Unknown(origin=command.origin, subject="the makefile", reason="none is found where make runs")
        return
    for goal in goals or ["all"]:
        yield Script(text=f"cmake --build {directory} --target {goal}", origin=Origin(path=lists, at=(goal,)))


MAKE_TARGETS = CommandExpander(name="Make targets", expand=_make_targets)
