"""super-linter: one step that runs many linters and fails on any finding (upstream #224).

`VALIDATE_<LINTER>` switches choose linters: none set runs all; any true runs only those; otherwise all but the false
ones. `DISABLE_ERRORS=true` makes it only report.

Each linter becomes the command of the tool we know it as (`LINTERS`); unknown linters are left out. Each runs over
its kind of files (`policy/linter_files.toml`) filtered by `FILTER_REGEX_INCLUDE`/`_EXCLUDE` (upstream #565); linters
that read whole directories (gitleaks, jscpd, checkov) are not filtered.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from emptyproof.facts.expansion import ENVIRONMENT_INPUT, USES_INPUT, Action, Selected
from emptyproof.tools.linter_files import SUPER_LINTER_FILES, selection

# Each `VALIDATE_<switch>` and the command it runs, as our tool for it runs (jscpd's configuration: see `_jscpd`).
LINTERS: Mapping[str, tuple[str, ...]] = {
    "BASH": ("shellcheck",),
    "SHELL_SHFMT": ("shfmt", "-d"),
    "PYTHON_BLACK": ("black", "--check", "--diff"),
    "PYTHON_FLAKE8": ("flake8",),
    "PYTHON_PYLINT": ("pylint",),
    "PYTHON_MYPY": ("mypy",),
    "PYTHON_RUFF": ("ruff", "check"),
    "JAVASCRIPT_ES": ("eslint",),
    "TYPESCRIPT_ES": ("eslint",),
    "JAVASCRIPT_PRETTIER": ("prettier", "--check"),
    "TYPESCRIPT_PRETTIER": ("prettier", "--check"),
    "GO": ("golangci-lint", "run"),
    "DOCKERFILE_HADOLINT": ("hadolint",),
    "MARKDOWN": ("markdownlint",),
    "GITHUB_ACTIONS": ("actionlint",),
    "TERRAFORM_TFLINT": ("tflint",),
    "TERRAFORM_FMT": ("terraform", "fmt", "-check"),
    "RUBY": ("rubocop",),
    "CLANG_FORMAT": ("clang-format", "--dry-run", "--Werror"),
    "KOTLIN": ("ktlint",),
    "GOOGLE_JAVA_FORMAT": ("google-java-format", "--dry-run", "--set-exit-if-changed"),
    "LUA": ("luacheck",),
    "RUST_CLIPPY": ("cargo", "clippy"),
    "RUST_2021": ("rustfmt", "--check", "--edition", "2021"),
    "GITLEAKS": ("gitleaks", "detect"),
    "CHECKOV": ("checkov", "-d", "."),
    "JSCPD": ("jscpd",),
    "SQLFLUFF": ("sqlfluff", "lint"),
    "KUBERNETES_KUBECONFORM": ("kubeconform",),
    "PHP_PHPSTAN": ("phpstan", "analyse"),
    "PHP_PSALM": ("psalm",),
    "PHP_PHPCS": ("phpcs",),
    "ANSIBLE": ("ansible-lint",),
    "CLOJURE": ("clj-kondo", "--lint", "."),
    "DART": ("dart", "analyze"),
    "SCALAFMT": ("scalafmt", "--test"),
    "LATEX": ("chktex",),
}
# The linters super-linter 3 had; the others came later.
VERSION_3 = frozenset(
    {"BASH", "PYTHON_BLACK", "PYTHON_FLAKE8", "PYTHON_PYLINT", "JAVASCRIPT_ES", "TYPESCRIPT_ES", "GO"}
    | {"DOCKERFILE_HADOLINT", "MARKDOWN", "TERRAFORM_TFLINT", "RUBY", "KOTLIN", "LUA", "ANSIBLE", "CLOJURE"}
)
# The major version in a `uses:` tag (`@v3.17.1`, `:slim-v7`); a commit names none.
_MAJOR = re.compile(r"[@:](?:slim-)?v(\d+)(?:\.\d+)*$")
_SWITCH = f"{ENVIRONMENT_INPUT}VALIDATE_"
# Path regexes every linter reads, and none does.
_INCLUDE, _EXCLUDE = "FILTER_REGEX_INCLUDE", "FILTER_REGEX_EXCLUDE"
# Which files are linted (all, or those a change touches), not which linters run.
_WHOLE_CODEBASE = f"{_SWITCH}ALL_CODEBASE"


def _switches(inputs: Mapping[str, str]) -> dict[str, bool]:
    """Each `VALIDATE_<linter>` switch the environment sets, on or off."""
    return {
        name.removeprefix(_SWITCH): value.strip().lower() == "true"
        for name, value in inputs.items()
        if name.startswith(_SWITCH) and name != _WHOLE_CODEBASE and value.strip().lower() in ("true", "false")
    }


def _linters(inputs: Mapping[str, str]) -> tuple[Selected, ...]:
    """The linters the switches leave on, among those the `uses:` version has, each with its files."""
    switches = _switches(inputs)
    on = {switch for switch, enabled in switches.items() if enabled}
    major = _MAJOR.search(inputs.get(USES_INPUT, ""))
    known = VERSION_3 if major and int(major[1]) <= 3 else LINTERS.keys()
    chosen = (switch for switch in LINTERS if switch in known and (switch in on if on else switches.get(switch, True)))
    return tuple(dict.fromkeys(_selected(switch, inputs) for switch in chosen))


def _selected(switch: str, inputs: Mapping[str, str]) -> Selected:
    """The linter of `switch`, over the filtered files of its kind unless it reads the whole workspace."""
    argv = _jscpd(inputs) if switch == "JSCPD" else LINTERS[switch]
    if (entry := SUPER_LINTER_FILES.get(switch)) is None:
        return Selected(argv)
    filters = {name: inputs.get(f"{ENVIRONMENT_INPUT}{name}", "") for name in (_INCLUDE, _EXCLUDE)}
    included, excluded = selection(
        entry, include=[(_INCLUDE, filters[_INCLUDE])], exclude=[(_EXCLUDE, filters[_EXCLUDE])]
    )
    return Selected(argv, included, excluded)


def _jscpd(inputs: Mapping[str, str]) -> tuple[str, ...]:
    """jscpd with `$LINTER_RULES_PATH/$JSCPD_CONFIG_FILE` (upstream #477).

    Without that file super-linter uses its own `threshold: 0` config (checked in v7.0.0 to v9.0.0), so jscpd is a gate
    (see `tools.jscpd`).
    """
    rules = inputs.get(f"{ENVIRONMENT_INPUT}LINTER_RULES_PATH", ".github/linters").strip("/") or "."
    name = inputs.get(f"{ENVIRONMENT_INPUT}JSCPD_CONFIG_FILE", ".jscpd.json")
    return ("jscpd", "--config", f"{rules}/{name}")


def _disabled_errors(inputs: Mapping[str, str]) -> str:
    on = inputs.get(f"{ENVIRONMENT_INPUT}DISABLE_ERRORS", "").strip().lower() == "true"
    return "super-linter only reports with DISABLE_ERRORS" if on else ""


SUPER_LINTER_ACTIONS = tuple(
    Action(name=name, runs=_linters, environment=True, advisory=_disabled_errors)
    for name in (
        "super-linter/super-linter",
        "super-linter/super-linter/slim",
        "github/super-linter",
        "github/super-linter/slim",
        "docker://ghcr.io/super-linter/super-linter",
        "docker://ghcr.io/github/super-linter",
        "docker://github/super-linter",
    )
)
