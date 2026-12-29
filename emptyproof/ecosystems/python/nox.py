"""nox: the commands `nox -s <sessions>` runs, from the sessions of noxfile.py (upstream #486).

noxfile.py is parsed with `ast`, never run. A session is a function decorated with `@nox.session`, named by the
function or `name=` (and `<name>-<python>` per Python). Its commands are its `session.run(...)` and
`session.run_always(...)` calls, including in noxfile functions it calls. A non-string argument becomes a variable
(`$SOURCES`), `*session.posargs` adds nothing, and a non-string program is unknown. `nox` without `-s` runs
`nox.options.sessions`, or every session.

A call behind an `if` that reads the environment (`os.environ.get("CI")`, `"CI" in os.environ`, a module-level name
set from one) is judged like a Ruby guard (`ecosystems.ruby.guards`) against the nox command's environment: skipped
where CI never meets it, required (unknown) where its environment does not settle it. Other conditions guard nothing.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import partial

from emptyproof.core import Context
from emptyproof.ecosystems.ruby.guards import Lookup, holds
from emptyproof.facts import Command, Origin, Unknown, resolved
from emptyproof.facts.arguments import program
from emptyproof.facts.conditions import ALWAYS, Condition, both, negated, requiring
from emptyproof.facts.expansion import CommandExpander, Expansion, Invocation, Only, found_at, variable
from emptyproof.parsing import Span

NOXFILE = "noxfile.py"
_RUNS = frozenset({"run", "run_always"})
_SESSION_OPTIONS = frozenset({"-s", "-e", "--session", "--sessions"})
_UNREAD_OPTIONS = frozenset({"-k", "--keywords", "-t", "--tags"})
# antsibull-nox's configuration; the Ansible profile reads its sessions.
_ANTSIBULL_NOX = "antsibull-nox.toml"
# Options that list or explain rather than run a session.
_LISTING = frozenset({"-l", "--list", "--list-sessions", "--json", "--help", "-h", "--version"})


@dataclass(slots=True)
class _Noxfile:
    path: str
    # Each session's name and its function; each module-level function by name.
    sessions: dict[str, ast.FunctionDef] = field(default_factory=dict)
    functions: dict[str, ast.FunctionDef] = field(default_factory=dict)
    default: list[str] | None = None
    # Module-level names and the values assigned them (`IN_CI = os.environ.get("CI") == "true"`).
    names: dict[str, ast.expr] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Guard:
    """An `if` a call is behind: its test as a Ruby guard (see the module), as written, and which branch."""

    test: str
    written: str
    holding: bool


def _is_session(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return (isinstance(target, ast.Attribute) and target.attr == "session") or (
        isinstance(target, ast.Name) and target.id in {"session", "nox_session"}
    )


def _session_name(function: ast.FunctionDef, decorator: ast.expr) -> str:
    keywords = decorator.keywords if isinstance(decorator, ast.Call) else []
    named = next((keyword.value for keyword in keywords if keyword.arg == "name"), None)
    return named.value if isinstance(named, ast.Constant) and isinstance(named.value, str) else function.name


def _default_sessions(statement: ast.stmt) -> list[str] | None:
    """`nox.options.sessions = ["lint"]`: the sessions nox runs by default."""
    if not isinstance(statement, ast.Assign) or ast.unparse(statement.targets[0]) != "nox.options.sessions":
        return None
    value = statement.value
    if not isinstance(value, (ast.List, ast.Tuple)):
        return None
    return [
        element.value for element in value.elts if isinstance(element, ast.Constant) and isinstance(element.value, str)
    ]


def _read(path: str, text: str) -> _Noxfile:
    noxfile = _Noxfile(path)
    for statement in ast.parse(text).body:
        if isinstance(statement, ast.FunctionDef):
            noxfile.functions[statement.name] = statement
            decorator = next((found for found in statement.decorator_list if _is_session(found)), None)
            if decorator is not None:
                noxfile.sessions[_session_name(statement, decorator)] = statement
        elif (default := _default_sessions(statement)) is not None:
            noxfile.default = default
        elif isinstance(statement, ast.Assign) and isinstance(target := statement.targets[0], ast.Name):
            noxfile.names[target.id] = statement.value
    return noxfile


_ENVIRON = ("os.environ.get", "os.getenv", "environ.get", "getenv")
# A test that reads no variable: it guards nothing (both its branches may run).
_OTHER = "other"


def _read_variable(node: ast.expr) -> str | None:
    """A variable read as Ruby's (`ENV["X"]`, `ENV.fetch("X", "d")`), or None."""
    if isinstance(node, ast.Subscript) and ast.unparse(node.value) in ("os.environ", "environ"):
        key = node.slice
        return f'ENV["{key.value}"]' if isinstance(key, ast.Constant) and isinstance(key.value, str) else None
    if not (isinstance(node, ast.Call) and ast.unparse(node.func) in _ENVIRON and node.args):
        return None
    name, default = node.args[0], node.args[1] if len(node.args) > 1 else None
    if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
        return None
    if default is None:
        return f'ENV["{name.value}"]'
    given = default.value if isinstance(default, ast.Constant) else None
    return f'ENV.fetch("{name.value}", "{given}")' if isinstance(given, str) else f'ENV.fetch("{name.value}", x)'


def _ruby(node: ast.expr, names: dict[str, ast.expr], seen: frozenset[str] = frozenset()) -> str:
    """A test as a Ruby guard over `ENV` (see `ecosystems.ruby.guards`); a part reading no variable is `_OTHER`."""
    if isinstance(node, ast.Name) and node.id in names and node.id not in seen:
        return _ruby(names[node.id], names, seen | {node.id})
    if isinstance(node, ast.BoolOp):
        operator = " && " if isinstance(node.op, ast.And) else " || "
        return operator.join(f"({_ruby(value, names, seen)})" for value in node.values)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return f"!({_ruby(node.operand, names, seen)})"
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return _compared(node.left, node.ops[0], node.comparators[0])
    return _read_variable(node) or _OTHER


def _compared(left: ast.expr, operator: ast.cmpop, right: ast.expr) -> str:
    """`os.environ.get("X") == "v"`, or `"X" in os.environ`, as Ruby."""
    named = left.value if isinstance(left, ast.Constant) and isinstance(left.value, str) else None
    if isinstance(operator, (ast.In, ast.NotIn)) and named and ast.unparse(right) in ("os.environ", "environ"):
        test = f'ENV.key?("{named}")'
        return f"!{test}" if isinstance(operator, ast.NotIn) else test
    if isinstance(operator, (ast.Eq, ast.NotEq)):
        read, text = (_read_variable(left), right) if _read_variable(left) else (_read_variable(right), left)
        if read and isinstance(text, ast.Constant) and isinstance(text.value, str) and '"' not in text.value:
            return f'{read} {"==" if isinstance(operator, ast.Eq) else "!="} "{text.value}"'
    return _OTHER


def _guards(noxfile: _Noxfile, node: ast.If) -> tuple[_Guard, _Guard] | None:
    """The guards of an `if`'s body and of its `else`, or None when its test reads no variable."""
    test = _ruby(node.test, noxfile.names)
    if "ENV" not in test:
        return None
    written = ast.unparse(node.test)
    return _Guard(test, written, holding=True), _Guard(f"!({test})", written, holding=False)


def _where(guards: tuple[_Guard, ...], lookup: Lookup) -> Condition | None:
    """Where calls behind `guards` run: None where CI never meets one, required where its environment doesn't
    settle one."""
    where = ALWAYS
    for guard in guards:
        held = holds(guard.test, lookup)
        if held is False:
            return None
        if held is None:
            required = requiring(guard.written)
            where = both(where, required if guard.holding else negated(required))
    return where


def _word(node: ast.expr) -> str | None:
    """An argument as a word: a string, `$name` for any other value, None for `*session.posargs`."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Starred) and ast.unparse(node.value).endswith("posargs"):
        return None
    return f"${ast.unparse(node.value if isinstance(node, ast.Starred) else node)}"


def _call(noxfile: _Noxfile, name: str, call: ast.Call) -> Invocation | Unknown | None:
    """The command a `session.run` call runs, or an unknown program; None for any other call."""
    if not (isinstance(call.func, ast.Attribute) and call.func.attr in _RUNS and call.args):
        return None
    origin = Origin(
        path=noxfile.path,
        at=(name,),
        span=Span(call.lineno, call.col_offset + 1, call.end_lineno, (call.end_col_offset or 0) + 1),
    )
    first = call.args[0]
    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
        reason = f"its program is not a string the {NOXFILE} writes"
        return Unknown(origin=origin, subject=f"the nox session {name}'s command", reason=reason, hides="commands")
    argv = tuple(word for node in call.args if (word := _word(node)) is not None)
    return Invocation(argv=argv, line=ast.unparse(call), origin=origin)


def _calls(
    noxfile: _Noxfile, node: ast.AST, guards: tuple[_Guard, ...]
) -> Iterator[tuple[ast.Call, tuple[_Guard, ...]]]:
    """Each call in `node`, in source order, with the guards it is behind."""
    if isinstance(node, ast.If) and (found := _guards(noxfile, node)) is not None:
        yield from _calls(noxfile, node.test, guards)
        for branch, guard in ((node.body, found[0]), (node.orelse, found[1])):
            for statement in branch:
                yield from _calls(noxfile, statement, (*guards, guard))
        return
    if isinstance(node, ast.Call):
        yield node, guards
    for child in ast.iter_child_nodes(node):
        yield from _calls(noxfile, child, guards)


@dataclass(frozen=True, slots=True)
class _Session:
    """A session being read: its name, the nox command's environment, and the functions already read."""

    name: str
    lookup: Lookup
    seen: set[str] = field(default_factory=set)


def _commands(
    noxfile: _Noxfile, session: _Session, function: ast.FunctionDef, guards: tuple[_Guard, ...] = ()
) -> Iterator[Expansion]:
    """The commands a session function runs, including via noxfile functions it calls (each once), where its guards
    let them."""
    session.seen.add(function.name)
    for node, behind in _calls(noxfile, function, guards):
        if (where := _where(behind, session.lookup)) is None:
            continue
        if (found := _call(noxfile, session.name, node)) is not None:
            yield found if where == ALWAYS or isinstance(found, Unknown) else Only(found, where)
        elif (
            isinstance(node.func, ast.Name)
            and (called := noxfile.functions.get(node.func.id))
            and called.name not in session.seen
        ):
            yield from _commands(noxfile, session, called, behind)


def _chosen(noxfile: _Noxfile, wanted: str) -> str | None:
    """The session a name chooses: by name, Python (`tests-3.12`) or parameters (`tests(a=1)`)."""
    return next(
        (name for name in noxfile.sessions if wanted == name or wanted.startswith((f"{name}-", f"{name}("))), None
    )


def _session_names(argv: tuple[str, ...]) -> list[str] | None:
    """The sessions `-s`/`--session` name (all words after it), or None."""
    names: list[str] | None = None
    taking = False
    for word in argv[1:]:
        option, equals, value = word.partition("=")
        if option in _SESSION_OPTIONS:
            names = [*(names or []), *([value] if equals else [])]
            taking = not equals
        elif word.startswith("-"):
            taking = False
        elif taking and names is not None:
            names.append(word)
    return names


def _unknown(command: Command, reason: str) -> Iterator[Expansion]:
    return iter((Unknown(origin=command.origin, subject="the nox sessions", reason=reason, hides="commands"),))


def _sessions(noxfile: _Noxfile, names: list[str], command: Command, lookup: Lookup) -> Iterator[Expansion]:
    for wanted in dict.fromkeys(names):
        if (name := _chosen(noxfile, wanted)) is None:
            reason = f"{NOXFILE} defines none"
            yield Unknown(origin=command.origin, subject=f"the nox session {wanted}", reason=reason, hides="commands")
        else:
            yield from _commands(noxfile, _Session(name, lookup), noxfile.sessions[name])


def _nox(command: Command, context: Context) -> Iterator[Expansion] | None:
    """`nox -s lint tests-3.12`, `nox --session=lint`, or `nox` (default sessions, else all)."""
    argv = resolved(command)
    if program(argv) != "nox":
        return None
    if any(word in _LISTING for word in argv):
        return iter(())
    if any(word.partition("=")[0] in _UNREAD_OPTIONS for word in argv):
        return _unknown(command, "the sessions -k or -t chooses are not read")
    antsibull = found_at(context, command.directory, (_ANTSIBULL_NOX,)) is not None
    if (path := found_at(context, command.directory, (NOXFILE,))) is None:
        return None if antsibull else _unknown(command, f"no {NOXFILE} is found")
    text = context.project.read_text(path)
    try:
        noxfile = _read(path, text)
    except SyntaxError as error:
        return _unknown(command, f"{NOXFILE} does not parse: {error.msg} (line {error.lineno})")
    if not noxfile.sessions and antsibull:
        return None  # antsibull-nox's sessions, which its own configuration defines (see the Ansible profile)
    names = _session_names(argv) or noxfile.default or list(noxfile.sessions)
    from emptyproof.ci import live_ci_facts  # the CI readers import the profiles

    return _sessions(noxfile, names, command, partial(variable, command, facts=live_ci_facts(context)))


NOX = CommandExpander(name="nox sessions", expand=_nox)

__all__ = ["NOX", "NOXFILE"]
