"""pre-commit and prek (same configuration): the hooks `pre-commit run` runs.

A local hook runs its `entry` with its `args`. A remote hook's entry is not read; it runs as its id (which by
convention names its tool) with its args. A hook whose types leave notebooks out runs on none
(`policy/pre_commit_hooks.toml`).

devenv generates an uncommitted configuration from the hooks `devenv.nix` enables; with no committed configuration,
those hooks are what `pre-commit run` runs.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import replace

from project_validator import policy_tables, yaml_support
from project_validator.core import Context
from project_validator.evidence import DEVENV, DEVENV_HOOKS, PRE_COMMIT_CONFIGURATION
from project_validator.facts import Command, Fact, Origin, Selection, Setting, Unknown
from project_validator.facts.arguments import positional
from project_validator.facts.expansion import Action, CommandExpander, Expansion, Invocation, Script, found_at
from project_validator.facts.nix_syntax import attributes
from project_validator.facts.pins import frozen_tags, hook_version, older_than
from project_validator.facts.settings import SettingsReader
from project_validator.facts.shell import split_words
from project_validator.facts.tools import REGEX

_PROGRAMS = frozenset({"pre-commit", "prek"})
# The stages `pre-commit run` runs when no --hook-stage is given; hooks without `stages` run in every stage.
_DEFAULT_STAGES = frozenset({"pre-commit", "commit"})


def _hooks(document: object) -> Iterator[tuple[int, int, str, Mapping[str, object], object]]:
    """(repo index, hook index, repo, hook, the repo's `rev:`) for each hook in a configuration document."""
    repos = document.get("repos") if isinstance(document, Mapping) else None
    for repo_index, repo in enumerate(repos if isinstance(repos, list) else []):
        hooks = repo.get("hooks") if isinstance(repo, Mapping) else None
        for hook_index, hook in enumerate(hooks if isinstance(hooks, list) else []):
            if isinstance(hook, Mapping) and isinstance(hook.get("id"), str):
                yield repo_index, hook_index, str(repo.get("repo", "")), hook, repo.get("rev")


def _runs_in(hook: Mapping[str, object], stage: str | None) -> bool:
    stages = hook.get("stages")
    if not isinstance(stages, list):
        return True
    return bool({str(found) for found in stages} & ({stage} if stage else _DEFAULT_STAGES))


def _expansion(
    path: str,
    at: tuple[str | int, ...],
    repo: str,
    hook: Mapping[str, object],
    document: Mapping[str, object],
    pinned: tuple[object, dict[str, str]],
) -> Expansion:
    """What a hook of `repo` runs; `pinned` is the repo's `rev:` and the configuration's `# frozen:` tags."""
    origin = Origin(path=path, at=at)
    args = hook.get("args")
    words = tuple(str(arg) for arg in args) if isinstance(args, list) else ()
    excluded, included = _selection(document, hook)
    excluded += _unread_types(repo, hook, *pinned)
    if repo == "local" and isinstance(entry := hook.get("entry"), str):
        text = " ".join((entry, *(f"'{word}'" for word in words)))
        return Script(text=text, origin=origin, excluded=excluded, included=included)
    return replace(_invocation(str(hook["id"]), words, repo, origin), excluded=excluded, included=included)


def _selection(document: Mapping[str, object], hook: Mapping[str, object]) -> tuple[Selection, Selection]:
    """(excluded, included) from the hook's and configuration's `exclude:` and `files:` regexes, from the root.

    A file must match both `files:`.
    """
    excluded = tuple(
        (".", str(found), REGEX) for found in (document.get("exclude"), hook.get("exclude")) if _set(found)
    )
    files = [str(found) for found in (document.get("files"), hook.get("files")) if _set(found)]
    if len(files) > 1:
        files = ["".join(f"(?=.*?(?:{found}))" for found in files)]
    return excluded, tuple((".", found, REGEX) for found in files)


def _set(pattern: object) -> bool:
    """Whether a `files:` or `exclude:` selects anything (pre-commit's defaults `''` and `^$` do not)."""
    return isinstance(pattern, str) and pattern not in ("", "^$")


def _invocation(hook: str, words: tuple[str, ...], repo: str, origin: Origin) -> Invocation:
    command = _COMMANDS_OF_HOOKS.get(hook, (hook,))
    return Invocation(argv=(*command, *words), line=f"the {hook} hook of {repo}", origin=origin)


_HOOK_TYPES = policy_tables.load("pre_commit_hooks")
_NOTEBOOK_TAGS = frozenset(_HOOK_TYPES["notebook_tags"])
_NOTEBOOKS_FROM = {
    repo: tuple(int(number) for number in release.split(".")) for repo, release in _HOOK_TYPES["notebooks_from"].items()
}
_NOTEBOOKS = (".", r"\.ipynb$", REGEX)


def _unread_types(repo: str, hook: Mapping[str, object], rev: object, frozen: dict[str, str]) -> Selection:
    """The files a hook's types leave out: notebooks, if its own `types`, `types_or` or `exclude_types` do, or, with no
    `types_or`, if its repository's hooks read them only from a later release than its `rev:` (#908). A commit with no
    `# frozen:` tag reads as current."""
    types, types_or, excluded = (_tags(hook.get(key)) for key in ("types", "types_or", "exclude_types"))
    if types_or is None:
        release = _NOTEBOOKS_FROM.get(repo.removesuffix("/").removesuffix(".git").lower())
        reads = release is None or not older_than(hook_version(rev, frozen), release)
    else:
        reads = not types_or or bool(types_or & _NOTEBOOK_TAGS)  # `[]` filters nothing, as pre-commit reads it
    reads = reads and (types or set()).issubset(_NOTEBOOK_TAGS) and not (excluded or set()) & _NOTEBOOK_TAGS
    return () if reads else (_NOTEBOOKS,)


def _tags(listed: object) -> set[str] | None:
    """A hook's `types`, `types_or` or `exclude_types` list; None if it does not set it."""
    return {str(tag) for tag in listed} if isinstance(listed, list) else None


# Hooks whose id is not the command they run.
_COMMANDS_OF_HOOKS = {
    "hadolint-docker": ("hadolint",),
    "buildifier": ("buildifier", "-mode=fix", "-lint=fix"),
    "buildifier-lint": ("buildifier", "-mode=diff", "-lint=warn"),
    "fortitude": ("fortitude", "check", "--force-exclude"),
}


_OPTIONS = frozenset(
    {
        "--hook-stage",
        "--config",
        "-c",
        "--color",
        "--files",
        "--from-ref",
        "--to-ref",
        "--source",
        "-s",
        "--origin",
        "-o",
    }
)


def _devenv_hooks(path: str, context: Context) -> dict[str, Origin]:
    """The ids of the hooks the `devenv.nix` at `path` enables, with where."""
    return {
        found[2]: Origin(path=path, at=found[:3])
        for found, value in attributes(context.project.read_text(path))
        if len(found) == 4 and found[0] in DEVENV_HOOKS and found[1] == "hooks" and found[3] == "enable"
        if value == "true"
    }


# A hooks attribute in a devenv.nix (`git-hooks.hooks`, `hooks = {`), not the `hooks` of `git-hooks`.
_HOOKS = re.compile(r"(?<![\w-])hooks\b")


def _hooks_unread(path: str, context: Context) -> bool:
    """Whether the `devenv.nix` at `path` sets hooks but none of their attributes is read (`lib.mkIf ci { … }`;
    #814)."""
    text = context.project.read_text(path)
    read = any(len(found) > 2 and found[0] in DEVENV_HOOKS and found[1] == "hooks" for found, _ in attributes(text))
    return not read and bool(_HOOKS.search(text))


def _devenv_run(path: str, enabled: dict[str, Origin], words: list[str], skipped: set[str]) -> Iterator[Expansion]:
    """The enabled devenv hooks `pre-commit run` runs: those named (or all), minus SKIP."""
    for hook, origin in enabled.items():
        if (not words or hook in words) and hook not in skipped:
            yield _invocation(hook, (), path, origin)


def _configuration(
    command: Command, context: Context, options: dict[str, str]
) -> tuple[str, object, dict[str, str]] | Unknown:
    """The configuration `pre-commit run` reads (else devenv's enabled hooks), parsed, with its commits' `# frozen:`
    tags; or why it cannot be read."""
    named = options.get("--config") or options.get("-c")
    path = found_at(context, command.directory, [named] if named else PRE_COMMIT_CONFIGURATION)
    if path is None and not named and (devenv := found_at(context, command.directory, [DEVENV])) is not None:
        if _hooks_unread(devenv, context):
            reason = f"the hooks {devenv} enables are set in a way that is not read"
            return Unknown(origin=command.origin, subject="the hooks", reason=reason)
        return devenv, _devenv_hooks(devenv, context), {}
    if path is None:
        return Unknown(origin=command.origin, subject="the hooks", reason="no pre-commit configuration is found")
    try:
        text = context.project.read_text(path)
        return path, yaml_support.load(text), frozen_tags(text)
    except yaml_support.YamlError as error:
        return Unknown(origin=command.origin, subject="the hooks", reason=f"{path} does not parse ({error})")


def _pre_commit_hooks(command: Command, context: Context) -> Iterator[Expansion] | None:
    """The configured hooks `pre-commit run` runs."""
    if command.argv[:2] not in {(program, "run") for program in _PROGRAMS}:
        return None
    words, options = positional(command.argv[1:], _OPTIONS)
    found = _configuration(command, context, options)
    if isinstance(found, Unknown):
        return iter((found,))
    path, document, frozen = found
    stage = options.get("--hook-stage")
    # pre-commit skips the hooks its SKIP variable names.
    listed = command.env.get("SKIP")
    skipped = {name.strip() for name in listed.split(",")} if listed else set()
    if path.endswith(DEVENV) and isinstance(document, dict):
        return _devenv_run(path, document, words, skipped)
    return (
        _expansion(
            path,
            ("repos", repo_index, "hooks", hook_index),
            repo,
            hook,
            document if isinstance(document, Mapping) else {},  # pragma: no mutate (only a mapping has hooks)
            (rev, frozen),
        )
        for repo_index, hook_index, repo, hook, rev in _hooks(document)
        if (not words or hook["id"] in words) and _runs_in(hook, stage) and hook["id"] not in skipped
    )


PRE_COMMIT_HOOKS = CommandExpander(name="pre-commit hooks", expand=_pre_commit_hooks)
_EXPRESSION = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)


def _action_arguments(value: str) -> list[str]:
    """An action's extra arguments as words, dropping `${{ }}` expressions (they choose refs, not hooks)."""
    return list(split_words(_EXPRESSION.sub(" ", value)))


# The pre-commit action runs every hook, or what its `extra_args` say.
PRE_COMMIT_ACTION = Action(
    name="pre-commit/action",
    runs=lambda inputs: (
        ("pre-commit", "run", "--show-diff-on-failure", *_action_arguments(inputs.get("extra_args", "--all-files"))),
    ),
)

# clowdhaus' Terraform action installs the hooks' tools and runs `pre-commit run` with its `args`.
TERRAFORM_PRE_COMMIT_ACTION = Action(
    name="clowdhaus/terraform-composite-actions/pre-commit",
    runs=lambda inputs: (
        (
            "pre-commit",
            "run",
            *_action_arguments(inputs.get("args", "--all-files --color always --show-diff-on-failure")),
        ),
    ),
)

# prek's action, with its own name for the arguments.
PREK_ACTION = Action(
    name="j178/prek-action",
    runs=lambda inputs: (
        ("prek", "run", "--show-diff-on-failure", *_action_arguments(inputs.get("extra-args", "--all-files"))),
    ),
)


def _read_hooks(path: str, text: str) -> Iterator[Fact]:
    """Each configured hook as a setting (repository, id, entry, arguments): it runs on commit, even if CI does not."""
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError as error:
        yield Unknown(origin=Origin(path=path), subject="the pre-commit hooks", reason=str(error), hides="settings")
        return
    for repo_index, hook_index, repo, hook, _rev in _hooks(document):
        args = hook.get("args")
        words = [str(hook["id"]), str(hook.get("entry", "")), *(map(str, args) if isinstance(args, list) else ())]
        origin = Origin(path=path, at=("repos", repo_index, "hooks", hook_index))
        yield Setting(origin=origin, tool="pre-commit", key="hook", value=" ".join((repo, *words)).strip())


PRE_COMMIT_SETTINGS = SettingsReader(name="pre-commit", files=PRE_COMMIT_CONFIGURATION, read=_read_hooks)
