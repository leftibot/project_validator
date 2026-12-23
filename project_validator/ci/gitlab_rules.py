"""Whether a GitLab job runs, by its `rules:` (or `only:`/`except:`), as far as the pipeline shows (upstream #361).

A rule's `if:` uses the pipeline's variables. Conditions on predefined variables (`CI_*`, `GITLAB_*`), `changes:` and
`exists:` depend on the run, so they hold in some runs. Other unset variables may come from project settings the
checkout does not show, so a condition on one is a requirement. The first matching rule decides by its `when:`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from project_validator.ci.merge_timing import NAMED, WORK, for_some_name, regex_takes_work_branch, timing

# A job that runs in the runs CI makes.
RUNS = True
# What a manual job requires.
MANUAL = "someone starts it"


class _Kind:
    """A value that is not known: one the run decides (`RUN`), or one the checkout does not show (`REQUIRED`)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name


_RUN, _REQUIRED = _Kind("RUN"), _Kind("REQUIRED")
type _Truth = bool | _Kind
type _Value = str | _Kind | None

_PREDEFINED = re.compile(r"(?:CI|GITLAB)_\w+|CI")
_TOKEN = re.compile(
    r"\s*(?:(?P<variable>\$\{?\w+\}?)|(?P<string>\"[^\"]*\"|'[^']*')|(?P<regex>/(?:\\.|[^/\\])*/[a-z]*)"
    r"|(?P<operator>==|!=|=~|!~|&&|\|\||\(|\))|(?P<null>null\b))"
)


class _NotRead(Exception):
    pass


def _tokens(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    at = 0
    while at < len(text.rstrip()):
        match = _TOKEN.match(text, at)
        if match is None:
            raise _NotRead(text)
        kind = str(match.lastgroup)
        found.append((kind, match[kind]))
        at = match.end()
    return found


def _either(left: _Truth, right: _Truth) -> _Truth:
    if left is True or right is True:
        return True
    if left is False or right is False:
        return right if left is False else left
    return _RUN if _RUN in (left, right) else _REQUIRED


def _both(left: _Truth, right: _Truth) -> _Truth:
    if left is False or right is False:
        return False
    if left is True or right is True:
        return right if left is True else left
    return _REQUIRED if _REQUIRED in (left, right) else _RUN


class _Expression:
    """A rule's `if:`, parsed and evaluated at once: `||` binds looser than `&&`, comparisons tighter."""

    def __init__(self, text: str, variables: Mapping[str, str]) -> None:
        self.tokens = _tokens(text)
        self.variables = variables
        self.at = 0

    def evaluate(self) -> _Truth:
        value = self.either()
        if self.at != len(self.tokens):
            raise _NotRead
        return value

    def next(self, *operators: str) -> bool:
        if self.at < len(self.tokens) and self.tokens[self.at][1] in operators:
            self.at += 1
            return True
        return False

    def either(self) -> _Truth:
        return self.joined(self.both, "||", _either)

    def both(self) -> _Truth:
        return self.joined(self.comparison, "&&", _both)

    def joined(self, operand: Callable[[], _Truth], operator: str, join: Callable[[_Truth, _Truth], _Truth]) -> _Truth:
        value = operand()
        while self.next(operator):
            value = join(value, operand())
        return value

    def comparison(self) -> _Truth:
        if self.next("("):
            value = self.either()
            if not self.next(")"):
                raise _NotRead
            return value
        left = self.operand()
        for operator in ("==", "!=", "=~", "!~"):
            if self.next(operator):
                return _compared(operator, left, self.operand())
        return left if isinstance(left, _Kind) else bool(left)

    def operand(self) -> _Value:
        if self.at >= len(self.tokens):
            raise _NotRead
        kind, text = self.tokens[self.at]
        self.at += 1
        if kind == "variable":
            name = text.strip("${}")
            if name in self.variables:
                return self.variables[name]
            return _RUN if _PREDEFINED.fullmatch(name) else _REQUIRED
        if kind == "string":
            return text[1:-1]
        if kind in ("regex", "null"):
            return None if kind == "null" else text
        raise _NotRead


def _compared(operator: str, left: _Value, right: _Value) -> _Truth:
    if isinstance(left, _Kind):
        return left
    if isinstance(right, _Kind):
        return right
    if operator in ("=~", "!~"):
        if right is None or not right.startswith("/"):
            raise _NotRead
        pattern, _, flags = right[1:].rpartition("/")
        found = re.search(pattern, left or "", re.IGNORECASE if "i" in flags else 0) is not None
        return found if operator == "=~" else not found
    return (left == right) if operator == "==" else (left != right)


def _truth(text: str, variables: Mapping[str, str]) -> _Truth:
    try:
        return _Expression(text, variables).evaluate()
    except (_NotRead, re.error):
        return _REQUIRED


def holds(text: str, variables: Mapping[str, str]) -> bool | None:
    """Whether an expression in GitLab's syntax holds under `variables`; None when that is not known."""
    truth = _truth(text, variables)
    return truth if isinstance(truth, bool) else None


type Outcome = bool | str


def _when(when: object) -> Outcome:
    return False if when == "never" else MANUAL if when == "manual" else RUNS


def _rules(rules: list[object], variables: Mapping[str, str]) -> Outcome:
    """The first matching rule decides; runs a run-dependent rule does not match go on to the next rule."""
    for index, rule in enumerate(rules):
        if not isinstance(rule, Mapping):
            continue
        written = rule.get("if")
        truth: _Truth = True if written is None else _truth(str(written), variables)
        if "changes" in rule or "exists" in rule:
            truth = _both(truth, _RUN)
        when = rule.get("when", "on_success")
        if truth is False or (truth is _RUN and when == "never"):
            continue
        if truth is True or truth is _RUN:
            return _when(when)
        if when != "never":
            return str(written)
        rest = _rules(rules[index + 1 :], variables)
        return rest if rest is False else f"not ({written})" + ("" if rest is True else f" and {rest}")
    return False


def _variables_truth(expressions: object, variables: Mapping[str, str]) -> tuple[_Truth, str]:
    written = [found for found in expressions if isinstance(found, str)] if isinstance(expressions, list) else []
    truth: _Truth = False
    for expression in written:
        truth = _either(truth, _truth(expression, variables))
    return truth, " or ".join(written)


def _only_except(job: Mapping[str, object], variables: Mapping[str, str]) -> Outcome:
    """`only:` and `except:`: refs and changes depend on the run; variables are settled as in rules."""
    outcome: Outcome = RUNS
    for key in ("only", "except"):
        found = job.get(key)
        if found is None:
            continue
        if not isinstance(found, Mapping) or "variables" not in found:
            continue  # refs, changes: some runs
        truth, written = _variables_truth(found["variables"], variables)
        if key == "except":
            truth, written = (not truth if isinstance(truth, bool) else truth), f"not ({written})"
        if truth is False:
            return False
        if truth is _REQUIRED:
            outcome = written if outcome is RUNS else f"{outcome} and {written}"
    return outcome


def job_requirement(job: Mapping[str, object], variables: Mapping[str, str]) -> Outcome:
    """Whether a job runs: `RUNS`, False (never), or what it requires, as written."""
    rules = job.get("rules")
    if isinstance(rules, list):
        return _rules(rules, variables)
    if job.get("when") in ("never", "manual"):
        return _when(job.get("when"))
    return _only_except(job, variables)


# The runs of a change, as GitLab's predefined variables and the `only:`/`except:` refs they match: before merge, a
# merge request and a push to the change's branch; after it, a schedule, a push to a named branch (`NAMED`: any name
# `only:` lists or the rules give), or of a tag (#807).
_CHANGE = "a-change"
type _Run = tuple[dict[str, str], tuple[str, ...], str | None]  # its variables, the ref kinds it is, its branch
_BEFORE_MERGE: tuple[_Run, ...] = (
    ({"CI_PIPELINE_SOURCE": "merge_request_event", "CI_MERGE_REQUEST_IID": "1"}, ("merge_requests",), None),
    ({"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_BRANCH": WORK}, ("branches", "pushes"), _CHANGE),
    ({"CI_PIPELINE_SOURCE": "external_pull_request_event"}, ("external_pull_requests",), None),
)
_AFTER_MERGE: tuple[tuple[str, _Run], ...] = (
    ("push", ({"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_BRANCH": NAMED}, ("branches", "pushes"), NAMED)),
    ("tag", ({"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_TAG": "v1"}, ("tags", "pushes"), None)),
    ("schedule", ({"CI_PIPELINE_SOURCE": "schedule", "CI_COMMIT_BRANCH": NAMED}, ("branches", "schedules"), NAMED)),
)
# What a run without them leaves empty, rather than run-dependent.
_UNSET = {"CI_COMMIT_BRANCH": "", "CI_COMMIT_TAG": "", "CI_MERGE_REQUEST_IID": ""}


def _ref_matches(ref: str, kinds: tuple[str, ...], branch: str | None, *, excepted: bool = False) -> bool:
    """Whether an `only:`/`except:` ref (a keyword, a branch name or a `/regex/`) holds a run of `kinds` on `branch`.
    The change's branch may have any work branch's name: an `only:` regex holds if it may take one, an `except:` one
    if it takes this one."""
    if ref in _REF_KEYWORDS:
        return ref in kinds
    if branch is None:
        return False
    if branch == NAMED:
        return True  # some named branch it lists
    end = ref.rfind("/")
    if ref.startswith("/") and end > 0 and set(ref[end + 1 :]) <= _REGEX_FLAGS:  # `/pattern/flags`
        if not excepted:  # on the change's branch: a named one matched above
            return regex_takes_work_branch(ref[1:end])
        try:
            return re.search(ref[1:end], branch) is not None
        except re.error:
            return True
    return ref == branch


_REGEX_FLAGS = frozenset("imsx")
_REF_KEYWORDS = frozenset(
    {"api", "branches", "chat", "external", "external_pull_requests", "merge_requests", "pipelines", "pushes"}
    | {"schedules", "tags", "triggers", "web"}
)


def _refs(found: object) -> list[str] | None:
    """The refs of an `only:` or `except:`, None when it names none."""
    listed = found.get("refs") if isinstance(found, Mapping) else found
    listed = [listed] if isinstance(listed, str) else listed
    return [str(ref) for ref in listed] if isinstance(listed, list) else None


def _in_refs(job: Mapping[str, object], kinds: tuple[str, ...], branch: str | None) -> bool:
    """Whether a run's refs are among the job's `only:` refs and not its `except:`. A job with neither runs in every
    pipeline the `workflow:` rules allow; with `except:` alone, its `only:` is branches and tags."""
    if "only" not in job and "except" not in job:
        return True
    only = _refs(job.get("only"))
    listed = ["branches", "tags"] if only is None else only
    excepted = _refs(job.get("except")) or []
    holds = any(_ref_matches(ref, kinds, branch) for ref in listed)
    # A name or pattern in `except:` may miss the named branch a run stands for; a keyword cannot.
    excluded = (ref for ref in excepted if ref in _REF_KEYWORDS or branch != NAMED)
    return holds and not any(_ref_matches(ref, kinds, branch, excepted=True) for ref in excluded)


def _gates_in(job: Mapping[str, object], workflow: object, variables: Mapping[str, str], run: _Run) -> bool:
    """Whether a job may run in `run` (variables, ref kinds, branch), not by hand nor only as allowed to fail."""
    given_variables, kinds, branch = run
    given = {**_UNSET, "CI_DEFAULT_BRANCH": NAMED, **variables, **given_variables}
    conditions = str([workflow, job.get("rules"), job.get("only"), job.get("except")])
    return for_some_name(conditions, given, lambda named: _gates_given(job, workflow, named, kinds, branch)) is True


def _gates_given(
    job: Mapping[str, object], workflow: object, given: Mapping[str, str], kinds: tuple[str, ...], branch: str | None
) -> bool:
    if isinstance(workflow, list) and _rules(workflow, given) in (False, MANUAL):
        return False
    rules = job.get("rules")
    if isinstance(rules, list):
        matched = _matched(rules, given)
        allowed = isinstance(matched, Mapping) and matched.get("allow_failure") is True
        return _rules(rules, given) not in (False, MANUAL) and not allowed
    return _in_refs(job, kinds, branch) and job_requirement(job, given) not in (False, MANUAL)


def after_merge(job: Mapping[str, object], variables: Mapping[str, str], workflow: object = None) -> str:
    """Why a job runs only after merge or by hand, else "": its rules, refs and the pipeline's `workflow:` rules run
    it in no merge request or push to the change's branch (or only as allowed to fail), but on a schedule, a push to
    a named branch or a tag (glib's sanitizers), or when started."""
    return timing(
        (_gates_in(job, workflow, variables, run) for run in _BEFORE_MERGE),
        ((name, _gates_in(job, workflow, variables, run)) for name, run in _AFTER_MERGE),
    )


def _matched(rules: list[object], variables: Mapping[str, str]) -> object:
    """The first rule that certainly matches, if any."""
    for rule in rules:
        if isinstance(rule, Mapping) and (rule.get("if") is None or _truth(str(rule["if"]), variables) is True):
            return rule
    return None


__all__ = ["MANUAL", "RUNS", "Outcome", "after_merge", "holds", "job_requirement"]
