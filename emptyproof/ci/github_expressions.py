"""Evaluating GitHub Actions expressions, as far as a checkout shows their values.

`runner.os`, `matrix.*` and workflow/job `env.*` are known (unset is empty); anything else (`github.*`, `secrets.*`,
`steps.*`, unknown functions) is unknown (None) unless the rest decides (`false && x`). As in GitHub, `&&`/`||`
yield the deciding operand (so `${{ a && 'x' || '' }}` renders a branch) and comparisons ignore case. Status
functions assume every step succeeds.

An unknown condition rests either on the run alone (event, branch, outputs, a computed matrix), so it holds in some
runs, or on configuration the checkout does not show (a secret, `hashFiles()`), which it then requires
(`requirement`, upstream #361).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import reduce

from emptyproof import policy_tables
from emptyproof.ci.github_expression_syntax import (
    Call,
    Comparison,
    ExpressionSyntaxError,
    Index,
    Literal,
    Logical,
    Node,
    Not,
    Reference,
    Value,
    parse,
)

_UNKNOWN = object()
# An unknown value with known truth (`x || 'a'` is truthy either way): it decides a condition, but is unknown
# otherwise.
_SOME_TRUTHY, _SOME_FALSY = object(), object()
_UNSEEN = (_UNKNOWN, _SOME_TRUTHY, _SOME_FALSY)
type Maybe = Value | object  # a Value, _UNKNOWN, _SOME_TRUTHY or _SOME_FALSY

_RUNNER_OS: Mapping[str, str] = policy_tables.load("runner_environment")["providers"]["GitHub Actions"]["by_os"][
    "RUNNER_OS"
]
# The expression inside each `${{ }}` of a value a caller passed.
_PASSED = re.compile(r"\$\{\{(.*?)\}\}")
_STATUS = {"success": True, "always": True, "failure": False, "cancelled": False}


@dataclass(frozen=True, slots=True, kw_only=True)
class Known:
    """What a checkout shows about one job: its OS, its matrix combination and its environment."""

    os: str
    matrix: Mapping[str, object]
    env: Mapping[str, str]
    # False when the matrix is computed by an expression, so its values are not seen.
    matrix_known: bool = True
    # A called workflow's inputs: its caller's `with:`, or the declared defaults.
    inputs: Mapping[str, str] = field(default_factory=dict)
    # Variables earlier steps set sometimes or to unknown values; and whether a non-GitHub action may have set any,
    # in which case a variable missing from `env` is not known to be unset.
    set_by_steps: frozenset[str] = frozenset()
    open_env: bool = False
    # The step supposed to have failed alone, to ask what a condition does then (`steps.<id>.outcome`).
    failed: str = ""


def _text(value: Maybe) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        # As JavaScript writes numbers: whole ones below 1e21 without a fraction.
        return str(int(value)) if value.is_integer() and abs(value) < 1e21 else repr(value)
    return str(value)


def _truthy(value: Maybe) -> Maybe:
    if value is _UNKNOWN or value is _SOME_TRUTHY or value is _SOME_FALSY:
        return _UNKNOWN if value is _UNKNOWN else value is _SOME_TRUTHY
    return value not in (None, False, 0.0, "")


class _Evaluator:
    """Walks an expression's tree (`github_expression_syntax`) with what the checkout shows about one job."""

    def __init__(self, known: Known) -> None:
        self.known = known
        # What left a value unknown: a context name (`github`), or an operation not evaluated.
        self.unseen: set[str] = set()
        # Whether evaluating an expression a caller passed.
        self.inside = False

    def value(self, node: Node) -> Maybe:
        if isinstance(node, Literal):
            return node.value
        if isinstance(node, Reference):
            return self.reference(node.name)
        if isinstance(node, Not):
            truth = _truthy(self.value(node.operand))
            return _UNKNOWN if truth is _UNKNOWN else not truth
        if isinstance(node, Comparison):
            left, right = self.value(node.left), self.value(node.right)
            if node.operator not in ("==", "!="):
                return self.unread("ordering", left, right)  # ordering is not evaluated
            return _compare(node.operator, left, right)
        if isinstance(node, Logical):
            return self.logical(node)
        if isinstance(node, Call):
            arguments = [self.value(argument) for argument in node.arguments]
            found = _function(node.name.lower(), arguments)
            return self.unread(f"{node.name}()", *arguments) if found is _UNKNOWN else found
        if isinstance(node, Index):
            # Indexes are not evaluated: unknown, resting on the indexed value (`github.event.commits[0]`).
            return self.unread("an index", self.value(node.target))
        return self.unread("an expression")

    def logical(self, node: Logical) -> Maybe:
        """`&&` or `||`; a disjunct resting on the run alone holds in some runs, whatever the others rest on."""
        values: list[Maybe] = []
        sources: list[set[str]] = []
        for operand in node.operands:
            outer, self.unseen = self.unseen, set()
            values.append(self.value(operand))
            sources.append(self.unseen)
            self.unseen = outer
        combine = _either if node.operator == "||" else _both
        found = reduce(lambda left, right: combine(node.operator, left, right), values[1:], values[0])
        unknown = [source for value, source in zip(values, sources, strict=True) if _truthy(value) is _UNKNOWN]
        run = [source for source in unknown if source <= _RUNS]
        self.unseen.update(*(run if node.operator == "||" and run else unknown))
        return found

    def unread(self, operation: str, *operands: Maybe) -> Maybe:
        """An operation not evaluated: unknown, resting on its unknown operands, or on itself."""
        if not any(operand in _UNSEEN for operand in operands):
            self.unseen.add(operation)
        return _UNKNOWN

    def reference(self, name: str) -> Maybe:
        head, _, rest = name.partition(".")
        if name == "runner.os" and self.known.os in _RUNNER_OS:
            return _RUNNER_OS[self.known.os]
        if head == "matrix" and self.known.matrix_known:
            return _lookup(self.known.matrix, rest)
        if head == "env" and not self.inside:
            if rest in self.known.env:
                return self.written(self.known.env[rest])
            if self.known.open_env or rest in self.known.set_by_steps:
                self.unseen.add("steps")
                return _UNKNOWN
            return ""
        if head == "inputs" and rest in self.known.inputs and not self.inside:
            return self.written(self.known.inputs[rest])
        if head == "steps" and self.known.failed:
            return _supposed(rest, self.known.failed)
        self.unseen.add(head)
        return _UNKNOWN

    def written(self, value: str) -> Maybe:
        """An environment variable's or input's value; unknown if it holds an expression not evaluable where written."""
        if "${{" not in value:
            return value
        # Its `env` and `inputs` are those where it was written, unknown here.
        self.inside = True
        for inner in _PASSED.findall(value):
            try:
                self.value(parse(inner))
            except ExpressionSyntaxError:
                self.unseen.add("an input")
        self.inside = False
        return _UNKNOWN


type _Combine = Callable[[str, Maybe, Maybe], Maybe]


def _supposed(field: str, failed: str) -> Maybe:
    """What `steps.<field>` holds when the step `failed` alone failed: a step's outcome; other fields are unknown."""
    step, _, asked = field.partition(".")
    if asked != "outcome":
        return _UNKNOWN
    return "failure" if step == failed else "success"  # pragma: no mutate (strings compare without case)


def _lookup(values: Mapping[str, object], dotted: str) -> Maybe:
    value: object = values
    for key in dotted.split("."):
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value if isinstance(value, (str, float, bool)) or value is None else str(value)


def _either(_: str, left: Maybe, right: Maybe) -> Maybe:
    """`a || b`: `a` if truthy, else `b` (the operand, not a boolean). With `a` unknown, only a truthy `b` decides its
    truth."""
    truth = _truthy(left)
    if truth is _UNKNOWN:
        return _SOME_TRUTHY if _truthy(right) is True else _UNKNOWN
    return left if truth else right


def _both(_: str, left: Maybe, right: Maybe) -> Maybe:
    """`a && b`: `a` if falsy, else `b`. With `a` unknown, only a falsy `b` decides its truth."""
    truth = _truthy(left)
    if truth is _UNKNOWN:
        return _SOME_FALSY if _truthy(right) is False else _UNKNOWN
    return right if truth else left


def _compare(operator: str, left: Maybe, right: Maybe) -> Maybe:
    if left in _UNSEEN or right in _UNSEEN or isinstance(left, _Structured) or isinstance(right, _Structured):
        return _UNKNOWN
    equal = _text(left).lower() == _text(right).lower()
    return equal if operator == "==" else not equal


class _Structured(str):
    """A JSON list or object from `fromJSON`: it renders as its text, but is not compared or searched as text."""


def _from_json(text: str) -> Maybe:
    """`fromJSON(text)`: a scalar's value, a list or object as `_Structured`; unknown for invalid JSON."""
    try:
        value = json.loads(text)
    except ValueError:
        return _UNKNOWN
    if isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    return value if isinstance(value, (str, float, bool)) or value is None else _Structured(text)


def _opaque(value: Maybe) -> bool:
    """Whether a value cannot be tested as text: unknown, or a JSON list or object."""
    return value in _UNSEEN or isinstance(value, _Structured)


def _function(name: str, arguments: list[Maybe]) -> Maybe:
    if name in _STATUS and not arguments:
        return _STATUS[name]
    if name == "fromjson" and len(arguments) == 1:
        return _UNKNOWN if arguments[0] in _UNSEEN else _from_json(_text(arguments[0]))
    tests: dict[str, Callable[[str, str], bool]] = {
        "contains": lambda text, part: part in text,
        "startswith": str.startswith,
        "endswith": str.endswith,
    }
    if name not in tests or len(arguments) != 2 or any(_opaque(argument) for argument in arguments):
        return _UNKNOWN
    text, part = (_text(argument).lower() for argument in arguments)
    return tests[name](text, part)


# Contexts that vary between runs (dispatch inputs, a computed matrix): a condition on them holds in some runs.
_RUNS = frozenset({"github", "steps", "needs", "job", "strategy", "matrix", "inputs"})


def requirement(condition: str, known: Known) -> str | None:
    """The `condition`, when it rests on configuration the checkout does not show; None if decided or run-dependent."""
    evaluator = _Evaluator(known)
    try:
        value = _truthy(evaluator.value(parse(condition)))
    except ExpressionSyntaxError:
        return condition
    return condition if value is _UNKNOWN and not evaluator.unseen <= _RUNS else None


def _parsed(expression: str, known: Known) -> Maybe:
    try:
        tree = parse(expression)
    except ExpressionSyntaxError:
        return _UNKNOWN
    return _Evaluator(known).value(tree)


def evaluate(condition: str, known: Known) -> bool | None:
    """Whether a job or step with `condition` runs, or None when the checkout does not show it."""
    value = _truthy(_parsed(condition, known))
    return None if value is _UNKNOWN else bool(value)


def rendered(expression: str, known: Known) -> str | None:
    """The text GitHub puts in place of `${{ expression }}`, or None when the checkout does not show it."""
    value = _parsed(expression, known)
    return None if value in _UNSEEN else _text(value)
