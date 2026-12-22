"""GitHub Actions: workflows parsed, each job's matrix expanded as GitHub does."""

from __future__ import annotations

import itertools
import json
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from project_validator import policy_tables, remote, yaml_support
from project_validator.ci import REPOSITORY, CiProvider, Load, ci_linter, step_references, strings
from project_validator.ci.github_expressions import Known, evaluate, rendered, requirement
from project_validator.facts import (
    NOTHING,
    ActionStep,
    CiJob,
    CiTriggers,
    Command,
    Fact,
    Location,
    Origin,
    PartlyRead,
    Unknown,
)
from project_validator.facts.exit_status import BY_HAND, ERREXIT, STRICT, Shell, only_fails, shell_of
from project_validator.facts.expansion import (
    ELSEWHERE,
    OUTSIDE,
    Action,
    advised,
    known_action,
    known_actions,
    required,
    runner_values,
    script_facts,
)
from project_validator.facts.manifests import nested
from project_validator.facts.shell import CMD, POSIX, POWERSHELL, Dialect, ShellSyntaxError, split_words
from project_validator.facts.tools import AFTER_MERGE, ON_LABEL, starts
from project_validator.includes import Chain, Refused, follow
from project_validator.limits import COMPOSITE_ACTIONS, REUSABLE_WORKFLOWS
from project_validator.platforms import detect_operating_systems, runner_architecture
from project_validator.templates import SHELL, Reference, Syntax, known
from project_validator.text import pattern
from project_validator.yaml_support import YamlError

if TYPE_CHECKING:
    from project_validator.core import Project

type Combination = dict[str, object]

_MATRIX = Syntax(re.compile(r"\$\{\{\s*matrix\.(?P<name>[\w.-]+)\s*\}\}"))
_RESERVED_MATRIX_KEYS = frozenset({"include", "exclude"})


def _lookup(combination: Combination, dotted: str) -> object | None:
    value: object = combination
    for key in dotted.split("."):
        if not isinstance(value, Mapping) or key not in value:
            return None
        value = value[key]
    return value


def substitute_matrix(text: str, combination: Combination, missing: str | None = None) -> str:
    """`text` with `${{ matrix.<key> }}` substituted; a missing key stays as written, or becomes `missing` (GitHub
    gives "")."""

    def replacement(reference: Reference) -> str | None:
        value = _lookup(combination, reference.name)
        if value is None:
            return missing
        return value if isinstance(value, str) else json.dumps(value)

    return _MATRIX.substituted(text, replacement)


# An expression GitHub evaluates before the shell runs the step.
EXPRESSION = re.compile(r"\$\{\{.*?\}\}")

# POSIX shells GitHub runs by name, and their options.
_NAMED_SHELLS = {"bash": STRICT, "sh": ERREXIT}
# Non-POSIX shells GitHub knows, and how each reads a script.
_DIALECTS = {"pwsh": POWERSHELL, "powershell": POWERSHELL, "cmd": CMD}
# Shells whose scripts are split into commands; any other `shell:` runs the script whole (`python {0}`).
_SHELLS = frozenset({*_NAMED_SHELLS, *_DIALECTS})


def custom_shell(shell: str | None) -> tuple[str, ...] | None:
    """The command line of a step's custom shell (`shell: Rscript {0}`), `{0}` being the script file; None for a known
    shell or none."""
    if shell is None:
        return None
    try:
        words = list(split_words(shell))
    except ShellSyntaxError:
        words = shell.split()
    if not words or words[0] in _SHELLS or _runs_a_shell(words):
        return None
    return tuple(words) if "{0}" in words else (*words, "{0}")


# A wrapper running the script in a known shell: one an action installs (`policy/shell_wrappers.toml`), or a word
# like `bash {0}` (`script -q -e -c "bash {0}"`).
_SHELL_OF_SCRIPT = re.compile(r"(?:ba|z|da|k)?sh(?:\s+-\w+)*\s+\{0\}")


def _runs_a_shell(words: list[str]) -> bool:
    wrappers = policy_tables.load("shell_wrappers")["wrappers"]
    return words[0] in wrappers or any(_SHELL_OF_SCRIPT.fullmatch(word) for word in words)


def _is_subset(entry: Mapping[str, object], combination: Combination) -> bool:
    return all(combination.get(key) == value for key, value in entry.items())


def _can_extend(entry: Mapping[str, object], original: Combination) -> bool:
    return all(original[key] == value for key, value in entry.items() if key in original)


def expand_matrix(matrix: object) -> list[Combination] | None:
    """Every combination GitHub would run, or None when the matrix is computed by an expression."""
    if matrix is None:
        return [{}]
    if not isinstance(matrix, Mapping):
        return None
    base = {key: value for key, value in matrix.items() if key not in _RESERVED_MATRIX_KEYS}
    includes = matrix.get("include", [])
    excludes = matrix.get("exclude", [])
    vectors = (*base.values(), includes, excludes)
    if not all(isinstance(vector, list) for vector in vectors):
        return None

    originals = [dict(zip(base, values, strict=True)) for values in itertools.product(*base.values())] if base else []
    originals = [c for c in originals if not any(_is_subset(entry, c) for entry in excludes)]
    return _with_includes(originals, includes) if base or includes else [{}]


def _with_includes(originals: list[Combination], includes: list[Mapping[str, object]]) -> list[Combination]:
    """GitHub's include rules: extend each original combination an entry fits, else add the entry."""
    expanded = [dict(original) for original in originals]
    additions: list[Combination] = []
    for entry in includes:
        targets = [result for original, result in zip(originals, expanded, strict=True) if _can_extend(entry, original)]
        for target in targets:
            target.update(entry)
        if not targets:
            additions.append(dict(entry))
    return expanded + additions


def _rendered_or_written(expression: str, known: Known) -> str:
    """What `${{ expression }}` renders as (maybe `""`), or the expression as written if unknown."""
    value = rendered(expression[3:-2], known)
    return expression if value is None else value


def _runs_on(job: Mapping[str, object], combination: Combination, inputs: Mapping[str, str] = NOTHING) -> str:
    """The `runs-on` labels, space-separated, with matrix and `inputs` expressions evaluated."""
    known = Known(os="unknown", matrix=combination, env={}, inputs=inputs)
    labels = job.get("runs-on", "")
    text = substitute_matrix(labels if isinstance(labels, str) else json.dumps(labels), combination, missing="")
    return EXPRESSION.sub(lambda match: _rendered_or_written(match[0], known), text)


def _runner_os(job: Mapping[str, object], combination: Combination, inputs: Mapping[str, str] = NOTHING) -> str:
    """The OS of a job in a combination: Linux in a container (with a non-empty image), else what `runs-on` names."""
    container = job.get("container")
    image = container.get("image") if isinstance(container, Mapping) else container
    if container is not None and (
        not isinstance(image, str) or _runs_on({"runs-on": image}, combination, inputs).strip()
    ):
        return "linux"
    found = detect_operating_systems(_runs_on(job, combination, inputs))
    return found[0] if found else "unknown"


def _combination_label(combination: Combination) -> str:
    return ", ".join(value if isinstance(value, str) else json.dumps(value) for value in combination.values())


def _job_label(name: str, combination: Combination, substitute: Callable[[str], str]) -> str:
    """The job's name as GitHub shows it: expressions evaluated, lines folded, and matrix values appended when it has
    no expression."""
    shown = " ".join(substitute(name).split())
    if EXPRESSION.search(name) or not combination:
        return shown
    return f"{shown} ({_combination_label(combination)})"


_EXPORT = re.compile(
    r"""(?:^|[;&]\s*)\s*(?:echo|printf)\s+(?:-\w+\s+)?["']?(?P<name>[A-Za-z_]\w*)=(?P<value>[^"'\n]*?)["']?"""
    r"""\s*>>\s*["']?\$\{?GITHUB_ENV\}?["']?\s*$""",
    re.MULTILINE,
)


_ASSIGNMENT = re.compile(r"(?:^|[;&]\s*)\s*(?:export\s+)?(?P<name>[A-Za-z_]\w*)=(?P<value>[^\s;&|]*)", re.MULTILINE)


# A value the shell computes when the step runs: a command substitution (`$(echo ... | sed ...)`, `` `date` ``).
_COMPUTED = re.compile(r"\$\(|`")

# A variable a script writes to $GITHUB_ENV.
_WRITTEN = re.compile(r"""\b([A-Za-z_]\w*)=[^\n>]*>>\s*["']?\$\{?GITHUB_ENV\b""")


def _after(step: Mapping[str, object], context: _Combination, known: Known) -> Known:
    """What later steps know of the environment after `step`: its $GITHUB_ENV writes, the names written only
    sometimes, and, after a non-GitHub action, that unset variables are not known to be unset."""
    if isinstance(run := step.get("run"), str):
        script = context.substitute(run)
        exported = _exported(script)
        computed = {name for name, value in exported.items() if _COMPUTED.search(value)}
        sometimes = set(_WRITTEN.findall(script))
        env = {name: value for name, value in {**known.env, **exported}.items() if name not in computed}
        known = replace(known, env=env, set_by_steps=known.set_by_steps | sometimes)
    uses = str(step.get("uses", "")).lower()
    if uses and (not uses.startswith("actions/") or uses.startswith("actions/github-script")):
        known = replace(known, open_env=True)
    return known


def _exported(script: str) -> dict[str, str]:
    """The variables a step's script exports via `$GITHUB_ENV`, with its own earlier assignments substituted."""
    exported: dict[str, str] = {}
    for match in _EXPORT.finditer(script):
        if _conditional(script, match.start() + match[0].index(match[0].lstrip(";& \t\n"))):
            continue  # set only sometimes (inside an `if`): not known
        assigned = {
            found["name"]: found["value"].strip("\"'") for found in _ASSIGNMENT.finditer(script, 0, match.start())
        }
        exported[match["name"]] = _substituted(match["value"], assigned)
    return exported


_OPENS = re.compile(r"(?:^|[;&|]\s*)\s*(?:if|case|while|until|for)\b", re.MULTILINE)
_CLOSES = re.compile(r"(?:^|[;&|]\s*)\s*(?:fi|esac|done)\b", re.MULTILINE)


def _conditional(script: str, at: int) -> bool:
    """Whether the command at `at` runs only sometimes: inside an `if`, `case` or loop, or after `&&` or `||`."""
    before = script[:at]
    if re.search(r"(?:&&|\|\|)\s*$", before):
        return True
    return len(_OPENS.findall(before)) > len(_CLOSES.findall(before))


def _substituted(value: str, assigned: Mapping[str, str]) -> str:
    return SHELL.substituted(value, known(assigned))


def _job_facts(
    path: str,
    job_id: str,
    job: Mapping[str, object],
    workflow: Mapping[str, object],
    caller: str = "",
    load: Load | None = None,
    inputs: Mapping[str, str] = NOTHING,
    advisory: str = "",
) -> Iterator[Fact]:
    """The facts of one job. For a reusable workflow, `caller` is the calling job and `inputs` what it passes. `load`
    reads local actions; `advisory` says why no step can fail a push or pull request, if so."""
    origin = Origin(path=path, at=("jobs", job_id))
    combine = partial(_Combination, origin, load=load, inputs=inputs, advisory=advisory)
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, Mapping) else None
    combinations = expand_matrix(_from_inputs(matrix, inputs) if inputs else matrix)
    if combinations is None:
        # Its steps still run, in unknown combinations: matrix values stay as written.
        reason = "it is computed by an expression"
        yield Unknown(origin=origin, subject=f"the matrix of job {job_id}", reason=reason, hides="matrix")
        yield from combine(f"{caller}{path}:{job_id}", {}, matrix_known=False).facts(job, workflow)
        return
    for index, combination in enumerate(combinations):
        identity = f"{caller}{path}:{job_id}" + ("" if len(combinations) == 1 else f"[{index}]")
        yield from combine(identity, combination).facts(job, workflow)


# A value that is one expression (`${{ fromJSON(inputs.include) }}`).
_WHOLE = re.compile(r"\s*\$\{\{(.*)\}\}\s*", re.DOTALL)


def _from_inputs(matrix: object, inputs: Mapping[str, str]) -> object:
    """A called workflow's matrix with each value that is one expression over its inputs evaluated (tox's
    `include: ${{ fromJSON(inputs.include) }}`); others stay as written."""

    def value(found: object) -> object:
        if not isinstance(found, str) or (whole := _WHOLE.fullmatch(found)) is None:
            return found
        text = rendered(whole[1], Known(os="", matrix={}, env={}, matrix_known=False, inputs=inputs))
        try:
            parsed = json.loads(text) if text is not None else None
        except ValueError:
            return found
        return parsed if isinstance(parsed, (list, dict)) else found

    if isinstance(matrix, Mapping):
        return {key: value(found) for key, found in matrix.items()}
    return value(matrix)


# A step's outcome as a condition names it: `if: steps.<id>.outcome == 'failure'`.
_OUTCOME = re.compile(r"\bsteps\.([\w-]+)\.outcome\b")


# vmactions' virtual machines (`vmactions/freebsd-vm`), in which the job's commands run.
_VIRTUAL_MACHINE = re.compile(r"vmactions/(\w+)-vm(?:@|$)", re.IGNORECASE)


def _virtual_machine(steps: list[object]) -> str | None:
    """The OS a step boots to run the job's commands (FreeBSD, ...), which the job counts as (upstream #224); its
    expressions still see the runner's."""
    for step in steps:
        uses = step.get("uses") if isinstance(step, Mapping) else None
        if isinstance(uses, str) and (found := _VIRTUAL_MACHINE.match(uses)):
            return found[1].lower()
    return None


def _rechecked(steps: list[object], known: Known) -> frozenset[str]:
    """The ids of steps whose failure a later step fails the job on: their `continue-on-error` only defers it. That
    step can only fail (`exit 1`, after what it prints), and its `if:` holds, or may hold, when the step alone failed
    (`steps.a.outcome == 'failure' || steps.b.outcome == 'failure'`; upstream #783)."""
    failing = (
        step
        for step in steps
        if isinstance(step, Mapping) and isinstance(run := step.get("run"), str) and only_fails(run)
    )
    return frozenset(
        name
        for step in failing
        if isinstance(condition := step.get("if"), str)
        for name in _OUTCOME.findall(condition)
        if evaluate(condition, replace(known, failed=name)) is not False
    )


@dataclass(frozen=True, slots=True)
class _Combination:
    """One matrix combination of a job, whose values are substituted into everything the job runs."""

    origin: Origin
    identity: str
    combination: Combination
    # What conditions and expressions are evaluated with, once the environment is known.
    known: Known | None = None
    load: Load | None = None
    # Whether the combination's values are known; if not, matrix expressions stay as written.
    matrix_known: bool = True
    # The default step shell (`defaults: run: shell:`).
    shell: str | None = None
    # The default `run` directory (`defaults: run: working-directory:`).
    working_directory: str | None = None
    # Why the steps cannot fail the workflow when the job (or composite action step) continues on error.
    advisory: str = ""
    # A called workflow's inputs (see `Known.inputs`).
    inputs: Mapping[str, str] = NOTHING
    # See `_rechecked`.
    rechecked: frozenset[str] = frozenset()
    # The folders the job checks its own repository out to (see `_checked_out_to`).
    moved: tuple[str, ...] = ()
    # What the job's condition requires beyond the checkout (see `requirement`).
    requires: str = ""
    # Whether the job runs in a `container:`, whose image may set any variable.
    contained: bool = False

    def substitute(self, text: str) -> str:
        """`text` as GitHub runs it: matrix values and known expressions substituted."""
        text = substitute_matrix(text, self.combination, missing="" if self.matrix_known else None)
        if (known := self.known) is None:
            return text
        return EXPRESSION.sub(
            lambda match: value if (value := rendered(match[0], known)) is not None else match[0], text
        )

    def substituted(self, value: object) -> dict[str, str]:
        """A mapping's values substituted; a mapping the matrix holds (`env: ${{ matrix.platform.env }}`) too."""
        if isinstance(value, str) and (named := _MATRIX_VALUE.fullmatch(value.strip())):
            found = nested(self.combination, *named[1].split("."))
            value = found if isinstance(found, Mapping) else value
        return {key: self.substitute(text) for key, text in strings(value).items()}

    def optional(self, value: object) -> str | None:
        return self.substitute(value) if isinstance(value, str) else None

    def _services(self, services: object) -> tuple[str, ...]:
        """The images of a job's service containers: `services: {postgres: {image: postgres:16}}`, or an image alone."""
        if not isinstance(services, Mapping):
            return ()
        images = (
            self.optional(service.get("image") if isinstance(service, Mapping) else service)
            for service in services.values()
        )
        return tuple(image for image in images if image)

    def runs(self, condition: object, known: Known) -> bool | None:
        """Whether a job or step with `condition` runs in this combination; None when the checkout does not show it.

        A condition that is not a string (`if: true`) is YAML's own value."""
        if condition is None:
            return True
        return evaluate(condition, known) if isinstance(condition, str) else bool(condition)

    def continues(self, holder: Mapping[str, object], known: Known, subject: str) -> Iterator[Unknown | str]:
        """Why the `holder`'s steps cannot fail the workflow: the advisory reason when `continue-on-error` holds or may
        hold, plus an `Unknown` about `subject` when it only may."""
        if self.advisory:
            yield self.advisory
            return
        continues = holder.get("continue-on-error")
        held = False if continues is None else self.runs(continues, known)
        if held is None:
            yield Unknown(origin=self.origin, subject=subject, reason=f"continue-on-error is {continues!r}")
        if held is not False:
            yield "continue-on-error"

    def facts(self, job: Mapping[str, object], workflow: Mapping[str, object]) -> Iterator[Fact]:
        env = {**self.substituted(workflow.get("env")), **self.substituted(job.get("env"))}
        os = _runner_os(job, self.combination, self.inputs)
        known = Known(os=os, matrix=self.combination, env=env, matrix_known=self.matrix_known, inputs=self.inputs)
        runs = self.runs(job.get("if"), known)
        if runs is False:
            return
        requires = "" if runs else requirement(str(job["if"]), known) or ""
        # `defaults: run:` of the workflow, then of the job.
        run = {**_run_defaults(workflow), **_run_defaults(job)}
        shell, directory = run.get("shell"), run.get("working-directory")
        advisory = ""
        for found in self.continues(job, known, f"whether job {self.origin.at[-1]} can fail the workflow"):
            if isinstance(found, Unknown):
                yield found
            else:
                advisory = found
        context = replace(
            self,
            known=known,
            shell=str(shell) if shell else None,
            advisory=advisory,
            requires=requires,
            contained=bool(job.get("container")),
        )
        yield from replace(context, working_directory=self.optional(directory)).job_facts(job, known)

    def job_facts(self, job: Mapping[str, object], known: Known) -> Iterator[Fact]:
        steps = job.get("steps")
        steps = steps if isinstance(steps, list) else []
        yield self._job(job, steps, known)
        rechecked = _rechecked(steps, known)
        moved, others = _checked_out_to(steps), _others(steps, self.load)
        for number, step in enumerate(steps):
            if isinstance(step, Mapping):
                # Earlier $GITHUB_ENV writes are in its environment and expressions.
                here = replace(self, known=known, rechecked=rechecked, moved=moved)
                found = here.step_facts(
                    Origin(path=self.origin.path, at=(*self.origin.at, "steps", number)), step, known
                )
                yield from (_placed(fact, moved, others[number]) for fact in found)
                known = _after(step, here, known)

    def _job(self, job: Mapping[str, object], steps: list[object], known: Known) -> CiJob:
        container = job.get("container")
        return CiJob(
            origin=self.origin,
            id=self.identity,
            provider=GITHUB_ACTIONS.name,
            name=_job_label(str(job.get("name", self.origin.at[1])), self.combination, self.substitute)
            + ("" if self.matrix_known else " (matrix computed by an expression)"),
            os=_virtual_machine(steps) or known.os,
            arch=runner_architecture(" ".join(re.findall(r"[\w.-]+", _runs_on(job, self.combination, self.inputs)))),
            matrix={
                key: value if isinstance(value, str) else json.dumps(value) for key, value in self.combination.items()
            },
            image=self.optional(container.get("image") if isinstance(container, Mapping) else container),
            services=self._services(job.get("services")),
            env=self.substituted(known.env),
            builds=not _has_only_others(steps, self.load),
        )

    def step_facts(
        self, origin: Origin, step: Mapping[str, object], known: Known, via: tuple[Origin, ...] = ()
    ) -> Iterator[Fact]:
        """The facts of a step that runs or may run, its unknown condition kept. A local composite action's steps run
        in the job too, `via` naming the steps using it."""
        runs = self.runs(step.get("if"), known)
        if runs is False:
            return
        condition = None if runs else self.optional(step.get("if"))
        needed = requirement(condition, known) if condition is not None else None
        context = replace(self, requires=" and ".join(filter(None, (self.requires, needed))))
        holder = {} if step.get("id") in self.rechecked else step
        for found in self.continues(holder, known, f"whether a step of job {self.origin.at[-1]} can fail it"):
            if isinstance(found, Unknown):
                yield replace(found, origin=origin)
            else:
                context = replace(context, advisory=found)
        yield from required(context.step_runs(origin, step, known, condition, via), context.requires)

    def step_runs(
        self, origin: Origin, step: Mapping[str, object], known: Known, condition: str | None, via: tuple[Origin, ...]
    ) -> Iterator[Fact]:
        """What a step runs: the action it uses (a local composite action's steps too), and its script."""
        if "uses" in step:
            inputs = self.substituted(step.get("with"))
            uses = _rooted_action(str(step["uses"]).strip(), self.moved)
            env = {**known.env, **self.substituted(step.get("env"))}
            yield ActionStep(
                origin=origin,
                job=self.identity,
                uses=uses,
                inputs=inputs,
                condition=condition,
                advisory=self.advisory,
                env=env,
            )
            # The repository's own action is at its root, "". Another repository's is read when cached and not modelled.
            if (directory := self._action_directory(uses, origin.path)) is not None:
                yield from self.composite_facts(origin, directory, inputs, known, (*via, origin))
        if isinstance(step.get("run"), str):
            yield from self.run_facts(origin, step, known, condition, via)

    def run_facts(
        self, origin: Origin, step: Mapping[str, object], known: Known, condition: str | None, via: tuple[Origin, ...]
    ) -> Iterator[Fact]:
        """The commands of a step's script, split by its shell, or one custom-shell command given the script. The
        runner's OS settles the script's tests on it (see `runner_values`)."""
        script = self.substitute(str(step["run"]))
        at, env = Origin(path=origin.path, at=(*origin.at, "run")), {**known.env, **self.substituted(step.get("env"))}
        directory = self.optional(step.get("working-directory")) or self.working_directory
        yield from _computed_directory(at, directory)
        if (custom := self.custom_command(step, script, at, env, directory)) is not None:
            yield replace(custom, condition=condition, via=via, advisory=self.advisory)
            return
        commands = script_facts(
            script,
            job=self.identity,
            origin=at,
            env=env,
            directory=directory,
            condition=condition,
            opaque=EXPRESSION,
            via=via,
            dialect=self.dialect(step, known),
            shell=self.exit_shell(step, known),
            contained=self.contained,
            runner=runner_values(GITHUB_ACTIONS.name, known.os),
        )
        yield from advised(commands, self.advisory)

    def custom_command(
        self, step: Mapping[str, object], script: str, at: Origin, env: Mapping[str, str], directory: str | None
    ) -> Command | None:
        """The one command a step runs under a custom shell (`shell: Rscript {0}`); None for a splitting shell."""
        if (custom := custom_shell(self.optional(step.get("shell")) or self.shell)) is None:
            return None
        argv = tuple(script if word == "{0}" else word for word in custom)
        return Command(origin=at, job=self.identity, argv=argv, line=script, env=env, directory=directory)

    def dialect(self, step: Mapping[str, object], known: Known) -> Dialect:
        """How a step's script is read: its `shell`, the job default, or the runner's (pwsh on Windows, else bash)."""
        shell = step.get("shell") or self.shell
        if shell is None:
            return POWERSHELL if known.os == "windows" else POSIX
        return _DIALECTS.get(str(shell).split()[0], POSIX)

    def exit_shell(self, step: Mapping[str, object], known: Known) -> Shell | None:
        """How a step's shell treats a failing command (see `Shell`). The default, `bash -e {0}`, lacks pipefail,
        unlike `shell: bash`; None for PowerShell, cmd, and computed shells."""
        if self.dialect(step, known) is not POSIX:
            return None
        shell = self.optional(step.get("shell")) or self.shell
        if shell is None:
            return ERREXIT
        if EXPRESSION.search(shell):
            return None
        return _NAMED_SHELLS.get(shell.strip()) or (shell_of(shell) if "{0}" in shell else None)

    def composite_facts(
        self, origin: Origin, directory: str, inputs: Mapping[str, str], known: Known, via: tuple[Origin, ...]
    ) -> Iterator[Fact]:
        """The steps of the local composite action in `directory`, inputs substituted."""
        found = self._action(directory)
        if found is None:
            yield Unknown(
                origin=origin,
                subject=_action_subject(directory),
                reason="its action.yml is not read",
                hides="commands",
            )
            return
        path, action = found
        runs = action.get("runs")
        steps = runs.get("steps") if isinstance(runs, Mapping) and runs.get("using") == "composite" else None
        if not isinstance(steps, list):
            return  # a JavaScript or Docker action, whose commands are its own code
        # Its action.yml's actions are the project's references too (upstream #489).
        yield from step_references(path, _uses_at(steps, ("runs", "steps")))
        # `via` holds the steps that led here, the workflow's first.
        reached = follow(Chain(tuple(step.path for step in via)), path, COMPOSITE_ACTIONS, verb="uses")
        if isinstance(reached, Refused):
            yield Unknown(origin=origin, subject=_action_subject(directory), reason=reached.reason, hides="commands")
            return
        values = {**_input_defaults(action.get("inputs")), **inputs}
        for number, step in enumerate(steps):
            if isinstance(step, Mapping):
                at = Origin(path=path, at=("runs", "steps", number))
                yield from self.step_facts(at, _with_inputs(step, values, known), known, via)

    def _action_directory(self, uses: str, at: str) -> str | None:
        """Where the action `uses` names from file `at` is: the project's own (`./`, or beside a remote file in its
        repository), or another repository's when the cache holds it and no known action models it."""
        if (directory := local_action(uses)) is not None:
            return remote.beside(at, directory) if remote.is_remote(at) else directory
        if known_action(uses) or (found := _remote_path(uses)) is None:
            return None
        return found if self._action(found) is not None else None

    def _action(self, directory: str) -> tuple[str, Mapping[str, object]] | None:
        for path in action_files(directory):
            if self.load is not None and isinstance(document := self.load(path), Mapping):
                return path, document
        return None


# A whole value naming a matrix entry (`${{ matrix.platform.env }}`).
_MATRIX_VALUE = re.compile(r"\$\{\{\s*matrix\.([\w.-]+)\s*\}\}")
_INPUTS = Syntax(re.compile(r"\$\{\{\s*inputs\.(?P<name>[\w-]+)\s*\}\}"))


def local_action(uses: str) -> str | None:
    """The directory of an action in the same repository (`./.github/actions/build`), else None."""
    path = _local(uses)
    return None if path is None else path.removesuffix("/")


def action_files(directory: str) -> tuple[str, ...]:
    """Where the metadata of the action in `directory` may be; `uses: ./` is the repository's own, at its root."""
    return tuple(f"{directory}/{name}" if directory else name for name in ("action.yml", "action.yaml"))


def _input_defaults(inputs: object) -> dict[str, str]:
    if not isinstance(inputs, Mapping):
        return {}
    found = ((name, spec.get("default")) for name, spec in inputs.items() if isinstance(spec, Mapping))
    return {
        str(name): str(default).lower() if isinstance(default, bool) else str(default)
        for name, default in found
        if default is not None
    }


# An expression using a composite action's inputs (`${{ inputs.shell != '' && inputs.shell || 'bash' }}`).
_INPUT_EXPRESSION = re.compile(r"\$\{\{((?:(?!\}\}).)*\binputs\.(?:(?!\}\}).)*)\}\}")


def _with_inputs[T](value: T, inputs: Mapping[str, str], known: Known | None = None) -> T:
    """`value` (a step or part) with each `${{ inputs.<name> }}` substituted ("" if unset), and with `known`, each
    other expression using inputs that it decides."""
    if isinstance(value, str):
        text = _INPUTS.substituted(value, lambda reference: inputs.get(reference.name, ""))
        if known is not None:
            scope = replace(known, inputs=dict(inputs))

            def render(found: re.Match[str]) -> str:
                value = rendered(found[1], scope)
                return found[0] if value is None else value

            text = _INPUT_EXPRESSION.sub(render, text)
        # The same JSON-like value comes back with its inputs filled in.
        return text  # type: ignore[return-value]
    if isinstance(value, Mapping):
        # The same JSON-like value comes back with its inputs filled in.
        return {key: _with_inputs(item, inputs, known) for key, item in value.items()}  # type: ignore[return-value]
    if isinstance(value, list):
        # The same JSON-like value comes back with its inputs filled in.
        return [_with_inputs(item, inputs, known) for item in value]  # type: ignore[return-value]
    return value


def _triggers(document: Mapping[object, object]) -> list[str]:
    """The events a workflow runs on."""
    triggers = document.get("on", document.get(True))  # YAML 1.1 reads a bare `on` as true
    names = [triggers] if isinstance(triggers, str) else list(triggers) if isinstance(triggers, (list, Mapping)) else []
    return [str(name) for name in names]


def _only_called(document: Mapping[object, object]) -> bool:
    """Whether a workflow runs only when another calls it (`on: workflow_call`)."""
    return _triggers(document) == ["workflow_call"]


# Comment and issue events: a workflow run only on them checks no push.
_CONVERSATION_EVENTS = frozenset(
    {"issue_comment", "issues", "pull_request_review_comment", "discussion", "discussion_comment"}
)


# When a job runs (ground-truth rule 5): before merge counts; after merge (`AFTER_MERGE`) only warns; by hand only
# counts for nothing.
_BEFORE_MERGE_EVENTS = frozenset({"pull_request", "pull_request_target", "merge_group"})
_BY_HAND_EVENTS = frozenset({"workflow_dispatch", "repository_dispatch"})
# Branch names that are the default or a release line: a push only to them runs after merge.
_MERGED_BRANCH = re.compile(
    r"^(main|master|trunk|develop|development|dev|stable|next|default|gh-pages|"
    r"(release|releases|rel|support|maint|maintenance|hotfix|v?\d)[\w./*-]*)$"
)


# What makes an entry of a branch filter a pattern (GitHub's filter syntax). An entry with none names one branch.
_BRANCH_PATTERN = re.compile(r"[*?+\[]")


def _one_branch(name: str) -> bool:
    """Whether a branch filter's entry takes no work branches: a default or release branch, or one branch by name."""
    return bool(_MERGED_BRANCH.match(name)) or not _BRANCH_PATTERN.search(name)


def _branches_merged(push: object) -> bool:
    """Whether a `push` trigger runs only on named branches (the default or release branches, or one written
    without a pattern: a change on any other branch never runs it, upstream #765), or only on tags."""
    if not isinstance(push, Mapping):
        return False
    branches = push.get("branches")
    if branches is None:
        return "tags" in push and "branches-ignore" not in push
    listed = [branches] if isinstance(branches, str) else branches if isinstance(branches, list) else []
    # An entry that takes branches away (`!name`) adds none.
    names = [name for name in (str(entry).strip() for entry in listed) if not name.startswith("!")]
    return bool(names) and all(map(_one_branch, names))


def _any_branch_pushed(document: Mapping[object, object]) -> bool:
    """Whether a push to any branch runs the workflow, not only one to named branches or of tags."""
    triggers = document.get("on", document.get(True))
    pushed = triggers.get("push") if isinstance(triggers, Mapping) else None
    return "push" in _triggers(document) and not _branches_merged(pushed)


def timing(document: Mapping[object, object]) -> str:
    """Why a workflow's steps run only after merge or by hand (`AFTER_MERGE`, `BY_HAND` with the events); "" when it
    runs before merge (a pull request, merge queue, push to any branch) or on another workflow (`workflow_run`)."""
    names = _triggers(document)
    if not names or set(names) & _BEFORE_MERGE_EVENTS or "workflow_run" in names or "workflow_call" in names:
        return ""
    if _any_branch_pushed(document):
        return ""
    if set(names) <= _BY_HAND_EVENTS:
        return f"{BY_HAND} (on: {', '.join(names)})"
    after = [name for name in names if name not in _BY_HAND_EVENTS]
    return f"{AFTER_MERGE} (on: {', '.join(after)})"


# Pull request activity that changes no code (upstream #587): a workflow run only on it checks no change.
_PULL_REQUEST_EVENTS = frozenset({"pull_request", "pull_request_target"})
_CODELESS_ACTIVITY = frozenset(
    {
        "labeled",
        "unlabeled",
        "assigned",
        "unassigned",
        "review_requested",
        "review_request_removed",
        "milestoned",
        "demilestoned",
        "locked",
        "unlocked",
        "closed",
    }
)


def _codeless(name: str, triggers: object) -> bool:
    """Whether trigger `name` fires only on activity that changes no code (`pull_request_target: types: [labeled]`)."""
    if name not in _PULL_REQUEST_EVENTS or not isinstance(triggers, Mapping):
        return False
    found = triggers.get(name)
    types = found.get("types") if isinstance(found, Mapping) else None
    listed = [types] if isinstance(types, str) else types if isinstance(types, list) else []
    return bool(listed) and {str(kind) for kind in listed} <= _CODELESS_ACTIVITY


# A workflow run only when a pull request is labelled runs before merge, but only on the pull requests someone labels:
# it warns (ground-truth rule 5): `ON_LABEL`. The label is named from the jobs' `if:`.
_LABEL_TESTS = (
    re.compile(r"labels\.\*\.name\s*,\s*['\"]([^'\"]+)['\"]"),
    re.compile(r"label\.name\s*==\s*['\"]([^'\"]+)['\"]"),
)


def _types(name: str, triggers: object) -> set[str]:
    found = triggers.get(name) if isinstance(triggers, Mapping) else None
    types = found.get("types") if isinstance(found, Mapping) else None
    return {str(kind) for kind in ([types] if isinstance(types, str) else types if isinstance(types, list) else [])}


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _base_only(document: Mapping[object, object]) -> bool:
    """Whether a workflow's only trigger that can come before merge is pull_request_target (others: by hand, schedule,
    conversation)."""
    names = set(_triggers(document)) - _BY_HAND_EVENTS - _CONVERSATION_EVENTS - {"schedule"}
    return names == {"pull_request_target"}


def labelled(document: Mapping[object, object]) -> str:
    """`ON_LABEL` with the labels its jobs test, when the workflow runs only as pull requests are labelled, else ""."""
    names, triggers = _triggers(document), document.get("on", document.get(True))
    if not names or not all(_codeless(name, triggers) and "labeled" in _types(name, triggers) for name in names):
        return ""
    texts = list(_strings(document.get("jobs")))
    labels = dict.fromkeys(label for test in _LABEL_TESTS for text in texts for label in test.findall(text))
    return f"{ON_LABEL} {' or '.join(repr(label) for label in labels)}".strip()


_LABELLERS = (".github/labeler.yml", ".github/labeler.yaml")
# What a step says that adds labels (`--add-label`, `labels: [...]`, a REST body, `addLabels`), and what removes one.
_ADDS_LABEL = re.compile(r"add[-_]?labels?|addLabels|[\"']?labels[\"']?\s*[:=]", re.IGNORECASE)
_REMOVES_LABEL = re.compile(r"remove|delete", re.IGNORECASE)


def _adds(step: object, label: str) -> bool:
    """Whether a workflow step adds `label`: an action adding labels, or a script line adding it; not one removing."""
    if not isinstance(step, Mapping) or _REMOVES_LABEL.search(str(step.get("uses", ""))):
        return False
    uses = str(step.get("uses", "")).lower()
    said = [*_strings(step.get("with")), *_strings(step.get("run"))]
    if "label" in uses and any(label in text for text in said):
        return True
    lines = (line for text in said for line in text.splitlines() if label in line)
    return any(_ADDS_LABEL.search(line) and not _REMOVES_LABEL.search(line) for line in lines)


def _labelling(project: Project, label: str) -> tuple[bool, str]:
    """(whether every pull request gets `label` automatically, the files that add it to some, joined, or ""). A file
    that does not parse adds no label (`_unparsed_labellers` notes a labeler; the CI reader, a workflow)."""
    for path in _LABELLERS:
        if project.exists(path) and isinstance(rules := yaml_support.loaded(project.read_text(path)), Mapping):
            found = rules.get(label)
            if found is not None:
                return any(text.strip() in ("**", "**/*", "*") for text in _strings(found)), path
    adding = (
        path
        for path in project.files_in(".github/workflows", (".yml", ".yaml"))
        if any(_adds(step, label) for step in _workflow_steps(yaml_support.loaded(project.read_text(path))))
    )
    return False, " and ".join(adding)


def _workflow_steps(document: object) -> Iterator[object]:
    """The steps of each job of a workflow document."""
    jobs = document.get("jobs") if isinstance(document, Mapping) else None
    lists = (
        job.get("steps") for job in (jobs.values() if isinstance(jobs, Mapping) else ()) if isinstance(job, Mapping)
    )
    return (step for found in lists if isinstance(found, list) for step in found)


def _unparsed_labellers(project: Project) -> Iterator[PartlyRead]:
    """A labeler file that does not parse: it adds no label (#834)."""
    for path in _LABELLERS:
        if project.exists(path) and isinstance(error := yaml_support.loaded(project.read_text(path)), YamlError):
            yield PartlyRead(origin=Origin(path=path), subject=f"the labels {path} adds", reason=str(error))


def relabelled(project: Project, facts: Iterable[Fact]) -> Iterator[Fact]:
    """`facts`, with runs only on a label that a labeler adds to every pull request counted as gating, and noting the
    workflow or labeler that adds it to some, and a labeler that does not parse once one is looked in."""
    cache: dict[str, tuple[bool, str]] = {}
    yield from _relabelled(project, facts, cache)
    if cache:
        yield from _unparsed_labellers(project)


def _relabelled(project: Project, facts: Iterable[Fact], cache: dict[str, tuple[bool, str]]) -> Iterator[Fact]:
    """`relabelled`'s facts, each label looked up once in `cache`."""
    for fact in facts:
        advisory = getattr(fact, "advisory", None)
        if not isinstance(advisory, str) or not advisory.startswith(ON_LABEL):
            yield fact
            continue
        advised = cast("Any", fact)  # pragma: no mutate (a cast only informs the types: a fact with an `advisory`)
        labels = re.findall(r"'([^']+)'", advisory)
        found = [cache.setdefault(label, _labelling(project, label)) for label in labels]
        if found and any(every for every, _ in found):
            yield replace(advised, advisory="")  # labelled on every pull request: it gates
        elif files := sorted({path for _, path in found if path}):
            said = f"{advisory} (by hand, or by {' and '.join(files)} on its own pull requests)"
            yield replace(advised, advisory=said)
        else:
            yield fact


def _checkout_inputs(steps: list[object]) -> Iterator[tuple[int, str, str]]:
    """Each `actions/checkout` step of a job: its number, the `repository:` it names ("" for the job's own) and its
    `path:` as written."""
    for number, step in enumerate(steps):
        if isinstance(step, Mapping) and str(step.get("uses")).startswith("actions/checkout@"):
            given = step.get("with")
            inputs = given if isinstance(given, Mapping) else {}
            yield number, str(inputs.get("repository", "")).strip(), str(inputs.get("path", ""))


def _checkouts(steps: list[object]) -> Iterator[tuple[int, str, str]]:
    """Each `actions/checkout` step of a job that says where it checks out to: its number, the `repository:` it names
    and the folder ("" for the workspace root)."""
    for number, repository, written in _checkout_inputs(steps):
        path = written.strip().strip("/").removeprefix("./")
        if "${{" not in path:
            yield number, repository, path


def _checked_out_to(steps: list[object]) -> tuple[str, ...]:
    """The folders a job checks its own repository out to (`actions/checkout` with `path:` and no other repository)."""
    own = ("", "${{ github.repository }}")
    return tuple(path for _, repository, path in _checkouts(steps) if path and repository in own)


def _another(load: Load | None) -> Callable[[str], bool]:
    """Whether a checkout's `repository:` names, in full, a repository that is not the project's. One an expression
    names may be the project's (a pull request's head)."""
    own = str(load(REPOSITORY) if load is not None else None).lower()
    return lambda repository: bool(repository) and "${{" not in repository and repository.lower() != own


def _has_only_others(steps: list[object], load: Load | None) -> bool:
    """Whether every `actions/checkout` of a job names another repository (#746): the job has none of the project's
    sources, so it builds none of it. A job that checks nothing out may test what another job built."""
    named = [repository for _, repository, _ in _checkout_inputs(steps)]
    return bool(named) and all(map(_another(load), named))


def _others(steps: list[object], load: Load | None) -> list[tuple[str, ...]]:
    """For each step of a job, the folders that hold another repository when it runs ("" is the workspace root):
    where the last `actions/checkout` before it put one (see `_another`)."""
    another = _another(load)
    placed = {number: (repository, path) for number, repository, path in _checkouts(steps)}
    held: dict[str, bool] = {}
    found = []
    for number in range(len(steps)):
        found.append(tuple(folder for folder, other in held.items() if other))
        if number in placed:
            repository, path = placed[number]
            held[path] = another(repository)
    return found


def _rooted_action(uses: str, moved: tuple[str, ...]) -> str:
    """`./source/.github/actions/x` as `./.github/actions/x` when the job checked the repository out to `source`."""
    for folder in moved:
        if uses.startswith(f"./{folder}/"):
            return "./" + uses.removeprefix(f"./{folder}/")
    return uses


def _placed(fact: Fact, moved: tuple[str, ...], others: tuple[str, ...]) -> Fact:
    """A fact of a step, a command where the job's checkouts put it: at the project's root where it runs in, or names,
    a folder the project is checked out to (`moved`, see `_at_root`); outside the project where it runs in a folder
    of `others` (upstream #742). A folder a variable names is left as written."""
    if not isinstance(fact, Command):
        return fact
    rooted = _at_root(fact, moved) if moved else fact
    here = fact.directory or "."
    named = (rooted.argv, rooted.directory or ".") != (fact.argv, here)
    taken = "" in others and not named and not here.startswith("$")
    # The root's own `/` is the start of an absolute path alone, which is outside already.
    if taken or any(f"{posixpath.normpath(here)}/".startswith(f"{folder}/") for folder in others):
        return replace(fact, directory=posixpath.normpath(posixpath.join(OUTSIDE, here)))
    return rooted


def _at_root(fact: Command, moved: tuple[str, ...]) -> Command:
    """A command of a job that checked the repository out to a folder, with that folder's paths as the repository's
    (`source/ci/build.sh` is `ci/build.sh`)."""

    def rooted(word: str) -> str:
        for folder in moved:
            if word == folder:
                return "."
            if word.startswith(f"{folder}/"):
                return word.removeprefix(f"{folder}/")
        return word

    directory = None if fact.directory is None else rooted(fact.directory)
    here = directory or "."

    def relative(word: str) -> str:
        """A relative path landing in the folder from elsewhere (`../source/ci/test.sh` from `build`)."""
        if "/" not in word or word.startswith(("-", "$")) or fact.directory is None:
            return rooted(word)
        landed = posixpath.normpath(posixpath.join(fact.directory, word))
        moved_to = rooted(landed)
        return posixpath.relpath(moved_to, here) if moved_to != landed else word

    return replace(fact, argv=tuple(map(relative, fact.argv)), directory=None if directory == "." else directory)


def _conversational(document: Mapping[object, object]) -> str:
    """Why no step can fail a push or pull request when the workflow runs only on comments, issues, or pull request
    activity that changes no code, else ""."""
    names, triggers = _triggers(document), document.get("on", document.get(True))
    quiet = names and all(name in _CONVERSATION_EVENTS or _codeless(name, triggers) for name in names)
    return f"on: {', '.join(names)}" if quiet else ""


def _computed_directory(origin: Origin, directory: str | None) -> Iterator[Unknown]:
    """A working directory computed by an expression, so where commands run is unknown."""
    if directory is not None and "${{" in directory:
        subject = f"the working directory {directory}"
        yield Unknown(origin=origin, subject=subject, reason="it is computed by an expression", hides="commands")


def _run_defaults(scope: Mapping[str, object]) -> dict[str, object]:
    defaults = scope.get("defaults")
    run = defaults.get("run") if isinstance(defaults, Mapping) else None
    return dict(run) if isinstance(run, Mapping) else {}


def _local(uses: object) -> str | None:
    """The path of a reusable workflow or action in the same repository (`./.github/workflows/build.yml`,
    `$/.github/actions/build`), else None."""
    text = str(uses)
    for prefix in ("./", "$/"):
        if text.startswith(prefix) and "@" not in text:
            return text.removeprefix(prefix)
    return None


def _trigger_facts(path: str, document: Mapping[object, object]) -> Iterator[CiTriggers]:
    """The events the workflow runs on, when it names any."""
    if events := _triggers(document):
        yield CiTriggers(
            origin=Origin(path=path, at=("on",)),
            provider=GITHUB_ACTIONS.name,
            events=tuple(events),
            any_branch=_any_branch_pushed(document),
        )


def workflow_facts(
    path: str,
    document: object,
    load: Load | None = None,
    caller: str = "",
    inputs: Mapping[str, str] = NOTHING,
    chain: Chain | None = None,
    inherited: str = "",
    base_only: bool = False,
) -> Iterator[Fact]:
    """The jobs of a workflow, one per matrix combination, with their commands and actions.

    A call to a local reusable workflow runs its jobs (via `load`) per calling combination, with the passed `inputs`;
    a remote one is unknown. `caller` names the calling jobs and `chain` the workflows on the way here; `base_only`,
    that the caller runs before merge only on pull_request_target.
    """
    if not isinstance(document, Mapping) or not isinstance(jobs := document.get("jobs"), Mapping):
        return
    if not caller and _only_called(document):
        return  # its jobs run where another workflow calls it
    if not caller:
        yield from _trigger_facts(path, document)
    # A called workflow has no reason of its own: it names `workflow_call`, which each of the reasons rules out.
    advisory = inherited or _cannot_gate(document)
    base_only = base_only or (not caller and _base_only(document))
    called = _Called(load, caller, inputs, chain or Chain.start(path))
    for job_id, job in jobs.items():
        if isinstance(job, Mapping):
            yield from _jobs_facts(path, str(job_id), job, document, called, advisory, base_only=base_only)


@dataclass(frozen=True, slots=True)
class _Called:
    """How a workflow is read: `load` for local actions and workflows, and, for a called one, the calling jobs, the
    inputs they pass and the workflows on the way here."""

    load: Load | None
    caller: str
    inputs: Mapping[str, str]
    chain: Chain


def _jobs_facts(
    path: str,
    job_id: str,
    job: Mapping[Any, Any],
    document: Mapping[Any, Any],
    called: _Called,
    advisory: str,
    *,
    base_only: bool,
) -> Iterator[Fact]:
    """The facts of one job of a workflow, or of the jobs it calls."""
    load, caller, inputs = called.load, called.caller, called.inputs
    if "uses" not in job:
        own = _job_advisory(advisory, job, base_only=base_only)
        found = _job_facts(path, job_id, job, document, caller, load, inputs, own)
    else:
        own = advisory
        found = _reusable_facts(path, job_id, job, load, caller, inputs, called.chain, advisory, base_only=base_only)
    yield from _gate_hiding_dropped(found, own, job, document)


# Why a job run on pull_request_target alone checks no change, and what checks it out: `actions/checkout` with `ref:`
# the head sha, head ref or a pull request ref, a `git fetch` of one, or `gh pr checkout` of one (rules §5).
WITHOUT_CHANGE = "it runs on pull_request_target without the pull request's code"
_CHANGE_REF = re.compile(
    r"github\.event\.pull_request\.(?:head\.(?:sha|ref)|merge_commit_sha)|github\.head_ref"
    r"|\bpull/(?:\$\{\{[^}]*\}\}|[\w.-]+)/(?:head|merge)\b"
)
_GH_PR_CHECKOUT = re.compile(r"\bgh\s+pr\s+checkout\s+[^\s;&|-]")


def _fetches_change(step: Mapping[object, object]) -> bool:
    """Whether a step checks out the pull request's code (see `WITHOUT_CHANGE`)."""
    given, run = step.get("with"), step.get("run")
    if str(step.get("uses")).startswith("actions/checkout@") and isinstance(given, Mapping):
        return bool(_CHANGE_REF.search(str(given.get("ref"))))
    fetched = isinstance(run, str) and "git fetch" in run and bool(_CHANGE_REF.search(run))
    return fetched or (isinstance(run, str) and bool(_GH_PR_CHECKOUT.search(run)))


def _job_advisory(advisory: str, job: Mapping[str, object], *, base_only: bool) -> str:
    """Why a job's steps cannot gate: the workflow's reason, else, run before merge only on pull_request_target,
    that it does not check out the change (#805)."""
    steps = job.get("steps")
    listed = steps if isinstance(steps, list) else ()
    found = any(isinstance(step, Mapping) and _fetches_change(step) for step in listed)
    return advisory or (WITHOUT_CHANGE if base_only and not found else "")


def _cannot_gate(document: Mapping[object, object]) -> str:
    """Why a workflow's runs cannot gate a change: run on a label, a comment or a schedule; else ""."""
    return labelled(document) or _conversational(document) or timing(document)


def _gate_hiding_dropped(
    found: Iterable[Fact], advisory: str, job: Mapping[object, object], document: Mapping[object, object]
) -> Iterator[Fact]:
    """A job's facts, without unknowns said to hide a gate where its runs can hide none."""
    # What a workflow that cannot gate a change runs hides no gate (upstream #587); nor does another repository's
    # workflow run before merge only on pull_request_target, which runs the base branch's code, not the change's
    # (ground-truth rule, 2026-12-06).
    quiet = advisory or ("uses" in job and _local(job["uses"]) is None and _base_only(document))
    return (fact for fact in found if not (quiet and isinstance(fact, Unknown) and fact.hides in _GATE_HIDING))


_GATE_HIDING = ("jobs", "commands")


def _reusable_facts(
    path: str,
    job_id: str,
    job: Mapping[str, object],
    load: Load | None,
    caller: str,
    inputs: Mapping[str, str],
    chain: Chain,
    inherited: str,
    *,
    base_only: bool,
) -> Iterator[Fact]:
    """The jobs of the reusable workflow `job_id` calls, per call (`_calls`); unknown if unread, unless a known action
    models it, making the call a step."""
    uses = str(job["uses"]).strip()
    found = _called(uses, load, chain, path)
    if isinstance(found, str) and _modelled(uses):
        yield from _modelled_call(path, job_id, job, f"{caller}{path}:{job_id}", uses)
        return
    if isinstance(found, str):
        yield Unknown(
            origin=Origin(path=path, at=("jobs", job_id)), subject=f"job {job_id}", reason=found, hides="jobs"
        )
        return
    reached, target = found
    if "with" not in job and _read_alone(reached.paths[-1], target):
        return  # the same jobs, read where they run before merge on their own
    for label, passed in _calls(job, target, inputs):
        identity = f"{caller}{path}:{job_id}{label} → "
        yield from workflow_facts(reached.paths[-1], target, load, identity, passed, reached, inherited, base_only)


def _read_alone(path: str, called: object) -> bool:
    """Whether a called workflow of this repository is also read on its own, running before merge: a call passing
    no inputs then runs the same jobs again."""
    if remote.is_remote(path) or not isinstance(called, Mapping):
        return False
    triggers = called.get("on", called.get(True))
    if isinstance(triggers, Mapping):
        triggers = {name: value for name, value in triggers.items() if name != "workflow_call"}
    elif isinstance(triggers, (str, list)):
        triggers = [name for name in ([triggers] if isinstance(triggers, str) else triggers) if name != "workflow_call"]
    alone = {**{key: value for key, value in called.items() if key not in ("on", True)}, "on": triggers}
    return bool(_triggers(alone)) and not _cannot_gate(alone)


def _modelled_call(path: str, job_id: str, job: Mapping[str, object], identity: str, uses: str) -> Iterator[Fact]:
    """A job whose call of a modelled reusable workflow is its one step; its runners are not read."""
    name = str(job.get("name", job_id))
    yield CiJob(
        origin=Origin(path=path, at=("jobs", job_id)),
        id=identity,
        provider=GITHUB_ACTIONS.name,
        name=name,
        os="unknown",
    )
    origin = Origin(path=path, at=("jobs", job_id, "uses"))
    yield ActionStep(origin=origin, job=identity, uses=uses, inputs=strings(job.get("with")))


def _modelled(uses: str) -> bool:
    """Whether a known action models the reusable workflow `uses` names (`owner/repo/.github/workflows/x.yml@ref`)."""
    workflow = uses.partition("@")[0].lower()
    return any(action.name.lower() == workflow for action in known_actions())


def _called(uses: str, load: Load | None, chain: Chain, at: str) -> tuple[Chain, object] | str:
    """The chain to the reusable workflow `uses` names from file `at`, and its document; or why it is not read.

    Another repository's is read from the cache (`remote`), unless a known action models it."""
    unread = f"it calls the reusable workflow {uses}, which is not read (--fetch fetches it)"
    called = _here(uses, at) or _own(uses, load) or (None if _modelled(uses) else _remote_path(uses))
    reached = follow(chain, called, REUSABLE_WORKFLOWS, verb="calls") if called is not None else Refused(unread)
    if isinstance(reached, Refused):
        return reached.reason
    target = load(reached.paths[-1]) if load is not None else None
    return unread if target is None else (reached, target)


def _calls(
    job: Mapping[str, object], called: object, inputs: Mapping[str, str]
) -> Iterator[tuple[str, dict[str, str]]]:
    """Each call a job makes of a reusable workflow: one per matrix combination (labelled `[index]` if several), with
    its evaluated `with:` inputs over the declared defaults. A computed matrix makes one call."""
    strategy = job.get("strategy")
    combinations = expand_matrix(strategy.get("matrix") if isinstance(strategy, Mapping) else None) or [{}]
    triggers = called.get("on", called.get(True)) if isinstance(called, Mapping) else None
    declared = triggers.get("workflow_call") if isinstance(triggers, Mapping) else None
    defaults = _input_defaults(declared.get("inputs") if isinstance(declared, Mapping) else None)
    for index, combination in enumerate(combinations):
        context = _Combination(
            Origin(path=""), "", combination, known=Known(os="unknown", matrix=combination, env={}, inputs=inputs)
        )
        label = "" if len(combinations) == 1 else f"[{index}]"
        passed = context.substituted(job.get("with"))
        # An unknown value is not the default either: it is kept as passed (see `Known.inputs`).
        yield label, {**defaults, **passed}


def _here(uses: object, at: str) -> str | None:
    """The path `./path` names from file `at`: in the project, or in the other repository a remote file is in."""
    path = _local(uses)
    return remote.beside(at, path) if path is not None and remote.is_remote(at) else path


def _remote_path(uses: str) -> str | None:
    """The remote file or folder `uses` names (see `remote.reference`); None for a local path or Docker image."""
    found = ELSEWHERE.match(uses.strip())
    if found is None:
        return None
    return remote.reference(found["repository"], found["path"] or "", found["ref"])


def _action_subject(directory: str) -> str:
    return f"the action {remote.shown(directory)}" if remote.is_remote(directory) else f"the action ./{directory}"


def _own(uses: object, load: Load | None) -> str | None:
    """The path of this repository's reusable workflow referenced by full name
    (`owner/repo/.github/workflows/x.yml@main`), else None."""
    text, _, _ref = str(uses).partition("@")
    owner, _, rest = text.partition("/")
    name, _, path = rest.partition("/")
    repository = load(REPOSITORY) if load is not None and path else None
    return path if isinstance(repository, str) and repository.lower() == f"{owner}/{name}".lower() else None


def _uses_at(steps: object, at: Location) -> list[tuple[str, Location]]:
    """The `uses` of each of `steps` (the list at `at`), with where it is written."""
    if not isinstance(steps, list):
        return []
    return [
        (str(step["uses"]).strip(), (*at, number, "uses"))
        for number, step in enumerate(steps)
        if isinstance(step, Mapping) and "uses" in step
    ]


def _uses(steps: object) -> list[str]:
    return [reference for reference, _ in _uses_at(steps, ())]


def action_references_at(document: object) -> list[tuple[str, Location]]:
    """Every reusable workflow (`jobs.<id>.uses`) and action (`jobs.<id>.steps[*].uses`) a workflow uses, with its
    location."""
    if not isinstance(document, Mapping) or not isinstance(jobs := document.get("jobs"), Mapping):
        return []
    found = {str(job_id): job for job_id, job in jobs.items() if isinstance(job, Mapping)}
    calls = [(str(job["uses"]).strip(), ("jobs", job_id, "uses")) for job_id, job in found.items() if "uses" in job]
    steps = [step for job_id, job in found.items() for step in _uses_at(job.get("steps"), ("jobs", job_id, "steps"))]
    return [*calls, *steps]


def action_references(document: object) -> list[str]:
    """Every reusable workflow (`jobs.<id>.uses`) and action (`jobs.<id>.steps[*].uses`) a workflow uses."""
    return [reference for reference, _ in action_references_at(document)]


ACTIONLINT = ci_linter(
    "actionlint",
    "GitHub Actions",
    "actionlint (rhysd/actionlint)",
    starts(("actionlint",), ("actionlint-docker",), ("actionlint-system",)),
)
# zizmor also finds workflow security problems (template injection, persisted credentials).
ZIZMOR = ci_linter("zizmor", "GitHub Actions", "zizmor (zizmorcore/zizmor-action)", starts(("zizmor",)))
ACTIONLINT_ACTIONS = tuple(
    Action(name=name, runs=lambda _inputs: (("actionlint",),))
    for name in ("raven-actions/actionlint", "devops-actions/actionlint", "docker://rhysd/actionlint")
)


GITHUB_ACTIONS = CiProvider(
    name="GitHub Actions",
    directories=(".github/workflows",),
    lint_hint="GitHub Actions: run actionlint (rhysd/actionlint) or zizmor (zizmorcore/zizmor-action) in CI",
    badges=(
        pattern(
            "GitHub Actions",
            r"/actions/workflows/[^/\s]+/badge\.svg|/workflows/[^/\s]+/badge\.svg|img\.shields\.io/github/actions/workflow/status/"
            r"|badgen\.net/github/(?:checks|status)/",
        ),
    ),
    step_references=action_references_at,
    facts=workflow_facts,
)
