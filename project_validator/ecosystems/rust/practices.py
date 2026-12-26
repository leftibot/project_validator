"""Rust's practices: the settings it asks for, and their wording (see `project_validator.facts.practices`)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.core import Context
from project_validator.ecosystems.rust import CARGO_OPTIONS, RUST_LANGUAGE
from project_validator.ecosystems.rust.lints import MANIFEST, lint_inheritors, package_reach, workspace_lint_tables
from project_validator.facts import Command, Fact, Facts, resolved
from project_validator.facts.build import BuildTarget
from project_validator.facts.practices import (
    Evidence,
    Practice,
    PracticeName,
    Requirement,
    Wording,
    always,
    ci_texts,
    kept_defaults,
    required,
    requirement_reader,
)
from project_validator.facts.scopes import Reached, package_reader
from project_validator.text import Pattern

CARGO_CONFIG_FILES = (".cargo/config.toml", ".cargo/config")


def _setting(name: str, regex: str) -> Pattern:
    return Pattern(name, re.compile(regex, re.MULTILINE))


# rustc's allow-by-default lint groups (`policy/warning_cores.toml`): one turned on goes beyond the defaults.
_GROUPS = "|".join(
    name.replace("_", "[_-]") for name in policy_tables.load("warning_cores")["rust"]["allow_by_default_groups"]
)
_ON = r"(?:warn|deny|forbid)"
# rustc's defaults lowered on a command line or in rustflags: `-A warnings`, `--cap-lints allow`.
_LOWERING = r"""-A[\s"',]*warnings\b|--allow[=\s]+warnings\b|--cap-lints[=\s"',]*allow\b"""


RUST_LINTS = (
    # Not on a line that sets RUSTDOCFLAGS, which denies rustdoc's lints only.
    _setting(
        "-D warnings",
        r"""^(?:(?!RUSTDOCFLAGS)[^\n])*?(?:-D[\s"',]*warnings\b|--deny[=\s]+warnings\b)"""
        r"""|\bdeny\s*\(\s*warnings\s*\)|^\s*warnings\s*=\s*["']deny["']""",
    ),
    # A category made errors (docs/rules.md section 2): `-D clippy::all`, `#![deny(clippy::all)]`, `[lints.clippy]`
    # `all = "deny"`.
    _setting(
        "-D clippy::all",
        r"""(?:-D|--deny[=\s])[\s"',]*clippy::all\b|\bdeny\s*\([^)]*\bclippy::all\b"""
        r"""|^\s*all\s*=\s*(?:["']deny["']|\{[^}\n]*\blevel\s*=\s*["']deny["'])""",
    ),
    # The rest of `compiler-warnings`: an allow-by-default group turned on, in `#![warn(...)]`, `[lints.rust]` or on
    # the command line.
    _setting(
        "an allow-by-default lint group",
        rf"""#!\[\s*{_ON}\s*\([^)]*\b(?:{_GROUPS})\b"""
        rf"""|^\s*(?:{_GROUPS})\s*=\s*(?:["']{_ON}["']|\{{[^}}\n]*\blevel\s*=\s*["']{_ON}["'])"""
        rf"""|(?:-[WDF]|--{_ON}[=\s])[\s"',]*(?:{_GROUPS})\b""",
    ),
    # What lowers rustc's defaults: `#![allow(warnings)]`, `[lints.rust] warnings = "allow"`, `-A warnings` or
    # `--cap-lints allow` in rustflags (#869); `--cap-lints warn` keeps them. Not on a line setting rustdoc's flags.
    _setting(
        "warnings lowered",
        r"""#!\[\s*allow\s*\([^)]*\bwarnings\b|^\s*warnings\s*=\s*(?:["']allow["']|\{[^}\n]*\blevel\s*=\s*["']allow["'])"""
        rf"""|^(?:(?!RUSTDOCFLAGS|rustdocflags)[^\n])*?(?:{_LOWERING})""",
    ),
)
_DENY_WARNINGS, _DENY_CLIPPY, _GROUP, _LOWERED = (required(lint) for lint in RUST_LINTS)

# A cargo command that compiles the crates.
_COMPILES = re.compile(rf"\bcargo\s+(?:{CARGO_OPTIONS}\s+)*(?:build|check|test|clippy|run|rustc|nextest)\b")
_LOWERS = re.compile(_LOWERING)


def _lowered_on(command: Command) -> bool:
    """Whether a command lowers rustc's defaults on its line or in its environment; rustdoc's flags lower only
    rustdoc's."""
    env = (value for name, value in command.env.items() if name != "RUSTDOCFLAGS")
    return bool(_LOWERS.search(" ".join((*resolved(command), *env))))


RUST_LINT_SETTINGS_FILES = (*CARGO_CONFIG_FILES, "Cargo.toml", "lib.rs", "main.rs")


_RUST_LINTS = (_DENY_WARNINGS, _DENY_CLIPPY, _GROUP, _LOWERED)


def _own_lints(path: str, text: str) -> str:
    """A file's text without `[workspace.lints]`, which counts only in the crates that inherit it (#589)."""
    return workspace_lint_tables(text)[0] if PurePosixPath(path).name == MANIFEST else text


_read_inherited = requirement_reader("Rust lint settings", (), _RUST_LINTS).read


def _inherited_warning_settings(context: Context) -> Iterator[Fact]:
    for crate, workspace in lint_inheritors(context):
        tables = workspace_lint_tables(context.project.read_text(workspace))[1]
        yield from _read_inherited(crate, tables)


RUST_WARNING_SETTINGS = replace(
    requirement_reader("Rust lint settings", RUST_LINT_SETTINGS_FILES, _RUST_LINTS, code=_own_lints),
    read_project=_inherited_warning_settings,
)


CARGO_PACKAGES = package_reader("Cargo", (MANIFEST,), re.compile(r"^\s*\[package\]", re.MULTILINE))


def _profile_reach(path: str, facts: Facts) -> Reached:
    """A manifest's `[profile]` reaches its workspace: the packages at and below it."""
    return package_reach(path, facts, below=True)


def _defaults(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
    """rustc's default warnings (the core, docs/rules.md section 2): in each crate, when CI compiles with cargo and no
    setting reaching the crate lowers them (#869)."""
    # A reusable step's script runs as the commands it expands to.
    matched = ci_texts(facts).matching(_COMPILES, ("cargo",))  # pragma: no mutate (hints narrow the search only)
    if all(_lowered_on(command) for command in matched if isinstance(command, Command)):
        return
    lowered = {
        target
        for setting in facts.settings(RUST_WARNING_SETTINGS.name)
        if setting.key == _LOWERED.name
        for target in package_reach(setting.path, facts).targets
    }
    crates = facts.where(BuildTarget, build_system="Cargo")
    units = [(crate.origin.path, Reached("Cargo", frozenset({crate.name}))) for crate in crates]
    yield from kept_defaults(units, lowered, lowering=any(_lowering(facts)))


def _lowering(facts: Facts) -> Iterator[str]:
    """The files lowering rustc's defaults, named where the core is missing."""
    return (setting.path for setting in facts.settings(RUST_WARNING_SETTINGS.name) if setting.key == _LOWERED.name)


_DEFAULTS = Requirement(name="rustc's default warnings", found=_defaults, lacking=_lowering)


WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=RUST_LANGUAGE,
    requirements=always(_DEFAULTS, _GROUP),
    reads=(RUST_WARNING_SETTINGS.name,),
    scope=package_reach,
    words=Wording(
        kind="Rust warning settings",
        separator=", ",
        hint="compile with cargo in CI, keeping rustc's default warnings (no #![allow(warnings)], -A warnings or "
        '--cap-lints allow), and turn on an allow-by-default group ([lints.rust] rust_2018_idioms = "warn")',
    ),
)


# Denying warnings anywhere the build reads it (RUSTFLAGS, clippy arguments, [lints.rust], `#![deny(warnings)]`), or
# a category: `-D clippy::all`.
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=RUST_LANGUAGE,
    requirements=always(_DENY_WARNINGS, _DENY_CLIPPY),
    any_one=True,
    reads=(RUST_WARNING_SETTINGS.name,),
    scope=package_reach,
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration, Cargo.toml, .cargo/config.toml or the crate roots",
        hint='deny warnings: RUSTFLAGS="-D warnings" in CI, cargo clippy -- -D warnings, or [lints.rust] '
        'warnings = "deny"',
    ),
)


# Release builds omit overflow checks unless the profile enables them.
_OVERFLOW_CHECKS = required(
    _setting(
        "release overflow-checks",
        r"^\[profile\.release\][^\[]*^\s*overflow-checks\s*=\s*true\b"
        r"""|-C[\s"',]*overflow-checks(?:=(?:on|yes|y|true))?(?![\w=-])""",
    )
)


RUST_HARDENING_SETTINGS = requirement_reader("Rust build settings", RUST_LINT_SETTINGS_FILES, (_OVERFLOW_CHECKS,))


HARDENING = Practice(
    name=PracticeName.HARDENING,
    languages=RUST_LANGUAGE,
    requirements=always(_OVERFLOW_CHECKS),
    reads=(RUST_HARDENING_SETTINGS.name,),
    scope=_profile_reach,
    words=Wording(
        kind="hardening options",
        hint="set overflow-checks = true in [profile.release] of Cargo.toml",
    ),
)


# Miri checks the tests for undefined behaviour; nightly's -Zsanitizer builds with a sanitizer.
# Each counts where its test run reaches (`cargo miri test -p one`, `cd one && ...`), and the sanitizer also where
# Cargo configuration's rustflags set it: everything below the configuration (docs/rules.md section 4). The sanitizer
# alone is the core, Miri the rest (section 2, #902).
_MIRI = required(
    _setting("cargo miri test", rf"\bcargo\s+(?:{CARGO_OPTIONS}\s+)*miri\s+(?:test|run|nextest)\b"),
    in_files=False,
    reached_by=("cargo test",),
)
_SANITIZER = required(_setting("-Zsanitizer", r"-Z\s*sanitizer=\w+"), reached_by=("cargo test",), core_only=True)
RUST_SANITIZER_SETTINGS = requirement_reader("Rust sanitizer settings", CARGO_CONFIG_FILES, (_SANITIZER,))

SANITIZERS = Practice(
    name=PracticeName.SANITIZERS,
    languages=RUST_LANGUAGE,
    requirements=always(_MIRI, _SANITIZER),
    any_one=True,
    reads=(RUST_SANITIZER_SETTINGS.name,),
    scope=package_reach,
    words=Wording(
        kind="sanitizers",
        hint="run cargo +nightly miri test, or build with RUSTFLAGS=-Zsanitizer=address on nightly, in CI",
        passed="sanitizers run in CI: {found}",
        failed="no sanitizer runs in CI; run cargo +nightly miri test or build with -Zsanitizer=address",
        question="whether a sanitizer runs in CI",
    ),
)
