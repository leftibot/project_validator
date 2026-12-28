"""Rust tools: test runners, coverage, formatters, analysers, scanners and auditors, and the settings they read."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from project_validator.ecosystems.rust import RUST_LANGUAGE, cargo_argv, cargo_subcommand
from project_validator.ecosystems.rust.lints import (
    CARGO_COMPILES,
    CRATE_FILES,
    crate_of,
    inherited_settings,
    package_reach,
)
from project_validator.ecosystems.rust.practices import CARGO_CONFIG_FILES, RUST_LINT_SETTINGS_FILES
from project_validator.facts import Command, Fact, Facts, Setting, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import has_option, option_values, starts_with
from project_validator.facts.audit import audited, auditor
from project_validator.facts.build import BuildTarget
from project_validator.facts.coverage import (
    Granularity,
    coverage_tool,
    floors,
    gated_by,
    measured,
    reported,
    thresholds,
)
from project_validator.facts.expansion import Action, joined
from project_validator.facts.formatting import Enforcement, flagged, format_tool, formatted
from project_validator.facts.paths import directory_of
from project_validator.facts.scopes import Reached
from project_validator.facts.security import scanned, scanner
from project_validator.facts.settings import SettingsReader, matched_settings, settings, toml_settings
from project_validator.facts.shell import split_words
from project_validator.facts.suppressions import GLOBAL, Disabler, Marker, formatter_marker
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import Run, defined_by, either, starts, when
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners

RUSTFMT_SETTINGS = SettingsReader(
    name="rustfmt",
    files=("rustfmt.toml", ".rustfmt.toml"),
    read=lambda path, text: toml_settings("rustfmt", path, text),
)


def _cargo_fmt(command: Command, facts: Facts) -> Run | None:
    """`cargo fmt --check` (`cargo +nightly fmt --all -- --check`) checks; `cargo fmt` applies."""
    argv = cargo_argv(resolved(command))
    if not starts_with(argv, ("cargo", "fmt")):
        return None
    return formatted(command, facts, checks="--check" in argv)


RUSTFMT = format_tool(
    name="rustfmt",
    languages=RUST_LANGUAGE,
    can={Enforcement.CHECK: "cargo fmt --check", Enforcement.APPLY: "cargo fmt"},
    formats=either(_cargo_fmt, flagged(("rustfmt",), checks=("--check",))),
    style=defined_by(files=("rustfmt",)),
    reads=("rustfmt",),
)


# An item's `#[rustfmt::skip]` needs no reason; the inner `#![rustfmt::skip]` skips the whole file.
RUSTFMT_SKIP = formatter_marker(
    "rustfmt", RUST_LANGUAGE, "Rust", whole=(r"#!\[rustfmt::skip\]", r"\s*(?:$|//|/\*|\*|#!\[)")
)

RUSTFMT_ACTION = Action(name="actions-rust-lang/rustfmt", runs=lambda _inputs: (("cargo", "fmt", "--check"),))


def _cargo_llvm_cov(command: Command, _: Facts) -> Run | None:
    if (argv := cargo_subcommand(command, "llvm-cov")) is None:
        return None
    branch = has_option(argv, "--branch")
    gated, ungated, unread = gated_by(argv, {"--fail-under-lines": LINE, "--fail-under-regions": REGION})
    path = PATH if has_option(argv, "--mcdc") else None
    return reported(LINE, REGION, BRANCH if branch else None, path, gated=gated, ungated=ungated, unread=unread)


def _tarpaulin_named(command: Command) -> list[str]:
    """The configuration file a tarpaulin run names (`--config`)."""
    argv = cargo_subcommand(command, "tarpaulin")
    return [joined(command.directory, path) for path in option_values(argv, "--config")] if argv else []


TARPAULIN_SETTINGS = SettingsReader(
    name="cargo-tarpaulin",
    files=("tarpaulin.toml", ".tarpaulin.toml"),
    read=lambda path, text: toml_settings("cargo-tarpaulin", path, text),
    named_by=_tarpaulin_named,
)


def _cargo_tarpaulin(command: Command, facts: Facts) -> Run | None:
    """Line coverage (branch with `--branch`), gated on the one figure by `--fail-under` or a configuration's
    `fail-under` (#918)."""
    if (argv := cargo_subcommand(command, "tarpaulin")) is None:
        return None
    configured = _tarpaulin_thresholds(command, facts)
    given = thresholds(argv, "--fail-under") or [(f"{found.key}: {found.value}", found.value) for found in configured]
    gates, ungated, unread = floors(given)
    branch = BRANCH if has_option(argv, "--branch", "-b") else None
    return reported(LINE, branch, gated=(LINE,) if gates else (), read=configured, ungated=ungated, unread=unread)


def _tarpaulin_thresholds(command: Command, facts: Facts) -> tuple[Setting, ...]:
    """The `fail-under` of each run configuration in the file tarpaulin reads: the one `--config` names, else
    tarpaulin.toml or .tarpaulin.toml in the project's root (beside the manifest `--manifest-path` names, the `--root`,
    or where it runs); none with `--ignore-config`."""
    argv = cargo_subcommand(command, "tarpaulin") or ()
    if has_option(argv, "--ignore-config"):
        return ()
    manifest = [directory_of(path) for path in option_values(argv, "--manifest-path")]
    root = (manifest or option_values(argv, "--root") or ["."])[-1]
    paths = _tarpaulin_named(command) or [
        joined(command.directory, str(PurePosixPath(root, name))) for name in TARPAULIN_SETTINGS.files
    ]
    configuration = facts.configured(TARPAULIN_SETTINGS.name, paths)
    found = facts.settings(TARPAULIN_SETTINGS.name, paths=filter(None, [configuration]))
    # Each table is a run configuration; a key outside one is no setting of tarpaulin's.
    return tuple(setting for setting in found if setting.key.partition(".")[2] == "fail-under")


def _grcov(command: Command, _: Facts) -> Run | None:
    argv = resolved(command)
    if not starts_with(argv, ("grcov",)):
        return None
    return reported(LINE, BRANCH if has_option(argv, "--branch") else None)


_MCDC = re.compile(r"-Z\s*coverage-options=\S*mcdc")


def _rustc_mcdc(command: Command, _: Facts) -> Run | None:
    """rustc's MC/DC instrumentation, on a command line or in RUSTFLAGS."""
    words = (" ".join(resolved(command)), command.env.get("RUSTFLAGS", ""))
    return measured(PATH) if any(_MCDC.search(word) for word in words) else None


LINE, REGION, BRANCH, PATH = Granularity.LINE, Granularity.REGION, Granularity.BRANCH, Granularity.PATH


CARGO_LLVM_COV = coverage_tool(
    name="cargo-llvm-cov",
    languages=RUST_LANGUAGE,
    can={
        LINE: "cargo llvm-cov",
        REGION: "cargo llvm-cov",
        BRANCH: "cargo llvm-cov --branch",
        PATH: "cargo llvm-cov --mcdc",
    },
    measures=_cargo_llvm_cov,
    gates={LINE: "cargo llvm-cov --fail-under-lines", REGION: "cargo llvm-cov --fail-under-regions"},
)


CARGO_TARPAULIN = coverage_tool(
    name="cargo-tarpaulin",
    languages=RUST_LANGUAGE,
    can={LINE: "cargo tarpaulin", BRANCH: "cargo tarpaulin --branch"},
    measures=_cargo_tarpaulin,
    gates={LINE: "cargo tarpaulin --fail-under"},
)


GRCOV = coverage_tool(
    name="grcov", languages=RUST_LANGUAGE, can={LINE: "grcov", BRANCH: "grcov --branch"}, measures=_grcov
)


RUSTC_MCDC = coverage_tool(
    name="rustc MC/DC",
    languages=RUST_LANGUAGE,
    can={PATH: "RUSTFLAGS=-Zcoverage-options=mcdc"},
    measures=_rustc_mcdc,
)


# `#[test]`, async runtimes' (`#[tokio::test]`) and wasm-bindgen's (`#[wasm_bindgen_test]`).
RUST_TEST_FILES = TestFiles(
    name="#[test] functions",
    languages=RUST_LANGUAGE,
    path=re.compile(r"\.rs$"),
    contains=re.compile(r"#\[(?:\w+::)*(?:wasm_bindgen_)?test\b"),
)


# Each package's name, as its manifest declares it: what `-p` selects.
CARGO_PACKAGE_NAMES = SettingsReader(
    name="Cargo package names",
    files=("Cargo.toml",),
    read=lambda path, text: toml_settings("Cargo package names", path, text, "package"),
)


def _selected(argv: tuple[str, ...], facts: Facts) -> Run:
    """A test run of the packages `-p` or `--package` selects (`cargo test -p one`, `-p 'o*'`); the whole workspace
    without `-p`, or when no manifest's name is read. Selecting only names no manifest declares (a dependency's
    tests) tests none of the project's packages (#902)."""
    names = option_values(argv, "-p", "--package")
    folders = {
        str(setting.value): directory_of(setting.path)
        for setting in facts.settings(CARGO_PACKAGE_NAMES.name)
        if setting.key == "name"
    }
    if not names or not folders:
        return tested()
    paths = tuple(
        dict.fromkeys(folder for name, folder in folders.items() if any(fnmatchcase(name, each) for each in names))
    )
    if paths:
        return replace(tested(), paths=paths)
    return replace(tested(), inert=f"-p {', '.join(names)} selects no package of this project")


_CARGO_TESTS = (
    ("cargo", "test"),
    ("cargo", "nextest"),
    ("cargo", "llvm-cov"),
    ("cargo", "tarpaulin"),
    ("cargo", "miri", "test"),
    ("cargo", "miri", "nextest"),
)


def _cargo_test(command: Command, facts: Facts) -> Run | None:
    """`cargo test`, nextest, llvm-cov, tarpaulin or Miri's test run (any toolchain and global options), on the packages
    `-p` selects; or `wasm-pack test` (upstream #482)."""
    argv = cargo_argv(resolved(command))
    if starts_with(argv, *_CARGO_TESTS):
        return _selected(argv, facts)
    return tested() if starts_with(argv, ("wasm-pack", "test")) else None


CARGO_TEST = test_runner(
    name="cargo test", languages=RUST_LANGUAGE, how="cargo test", runs=_cargo_test, tests=tests_of(RUST_TEST_FILES.name)
)


# Forbidding unsafe code crate-wide (manifest lints, crate attribute or command line) makes the compiler reject code
# whose memory safety it cannot check.
_FORBIDS_UNSAFE = re.compile(r"#!\[\s*(?:forbid|deny)\s*\([^)]*\bunsafe_code\b")


_UNSAFE_FLAG = re.compile(r"""-[FD][\s"',]*unsafe_code\b|--(?:forbid|deny)[=\s]+unsafe_code\b""")


_FORBIDDEN = frozenset({"forbid", "deny"})


def _flags(value: object) -> str:
    return " ".join(map(str, value if isinstance(value, tuple) else (value,)))


def _cargo_configuration(path: str, text: str) -> Iterator[Fact]:
    """Cargo configuration rustflags that forbid unsafe code."""
    for fact in toml_settings("Rust lints", path, text, "build"):
        if not isinstance(fact, Setting):
            yield fact
        elif fact.key == "rustflags" and _UNSAFE_FLAG.search(_flags(fact.value)):
            yield from settings("Rust lints", path, (("unsafe_code", "forbid"),))


def _read_unsafe_code(path: str, text: str) -> Iterator[Fact]:
    """Where unsafe code is forbidden: manifest lints, a crate attribute, or Cargo configuration rustflags."""
    if PurePosixPath(path).parent.name == ".cargo":
        yield from _cargo_configuration(path, text)
    elif PurePosixPath(path).name == "Cargo.toml":
        yield from _unsafe_code_lints(toml_settings("Rust lints", path, text, "lints", "rust"))
    else:
        yield from matched_settings("Rust lints", path, text, {"unsafe_code": (_FORBIDS_UNSAFE, "forbid")})


def _unsafe_code_lints(found: Iterable[Fact]) -> Iterator[Fact]:
    return (fact for fact in found if not isinstance(fact, Setting) or fact.key.startswith("unsafe_code"))


RUST_LINT_SETTINGS = SettingsReader(
    name="Rust lints",
    files=RUST_LINT_SETTINGS_FILES,
    read=_read_unsafe_code,
    read_project=lambda context: _unsafe_code_lints(inherited_settings(context, "Rust lints", "rust")),
)


def _unsafe_forbidden(command: Command, facts: Facts) -> Run | None:
    """A cargo build with unsafe code forbidden by settings or flags."""
    argv = cargo_argv(resolved(command))
    if not starts_with(argv, *(("cargo", compiles) for compiles in CARGO_COMPILES)):
        return None
    rustflags = command.env.get("RUSTFLAGS", "")  # pragma: no mutate (a default without the flag reads the same)
    if _UNSAFE_FLAG.search(" ".join((*argv, rustflags))):
        return scanned()
    read = [setting for setting in facts.settings("Rust lints") if str(setting.value) in _FORBIDDEN]
    return scanned(read=read) if read and _covers_every_crate(read, facts) else None


def _covers_every_crate(forbidding: list[Setting], facts: Facts) -> bool:
    """Whether unsafe code is forbidden build-wide: by Cargo configuration, or in every crate. A package's own
    `[lints]` (the root's too) cover that crate only; `[workspace.lints]` cover the members that inherit them."""
    from project_validator.facts.structure import SourceFile  # structure reads the profiles

    configured = [setting for setting in forbidding if PurePosixPath(setting.path).parent.name == ".cargo"]
    if any(setting.path in CARGO_CONFIG_FILES for setting in configured):
        return True
    crate_roots = {
        crate_of(source.path, facts) for source in facts.of(SourceFile) if PurePosixPath(source.path).name in _ROOTS
    }
    # One below the root reaches the packages below it that cargo is run from there for (#968).
    reached = {name for setting in configured for name in package_reach(setting.path, facts).targets}
    covered = {crate_of(setting.path, facts) for setting in forbidding if setting not in configured}
    cargo = facts.where(BuildTarget, build_system="Cargo")  # pragma: no mutate (a Cargo target's name is its manifest)
    covered |= {target.directory for target in cargo if target.name in reached}
    return crate_roots <= covered if crate_roots else "." in covered


_ROOTS = frozenset({"lib.rs", "main.rs"})


SECURITY_SCANNERS = (
    scanner(
        name="unsafe_code forbidden",
        languages=RUST_LANGUAGE,
        how='unsafe_code = "forbid" in [lints.rust]',
        scans=_unsafe_forbidden,
        reads=("Rust lints",),
    ),
    *multi_language_scanners(RUST_LANGUAGE),
)


_DENY_CHECKS = frozenset({"advisories", "bans", "licenses", "sources"})


def _cargo_deny(command: Command, _facts: Facts) -> Run | None:
    """`cargo deny check`, which checks advisories unless limited to other checks."""
    argv = cargo_argv(resolved(command))
    if not starts_with(argv, ("cargo", "deny"), ("cargo-deny",)) or "check" not in argv:
        return None
    checks = _DENY_CHECKS.intersection(argv)
    return audited() if not checks or "advisories" in checks else None


# No Rust-specific function length limiter here (clippy's too_many_lines is off by default).
FUNCTION_LENGTH_LIMITERS = function_length_limiters(RUST_LANGUAGE)


AUDITORS = (
    auditor(
        name="cargo audit",
        languages=RUST_LANGUAGE,
        how="cargo audit",
        audits=when(starts(("cargo", "audit"), ("cargo-audit",)), audited),
    ),
    auditor(name="cargo deny", languages=RUST_LANGUAGE, how="cargo deny check advisories", audits=_cargo_deny),
    *multi_ecosystem_audits(RUST_LANGUAGE),
)


# PyO3/maturin-action runs maturin `command` (default `build`) with its `args`, building Python wheels.
MATURIN_ACTION = Action(
    name="PyO3/maturin-action",
    runs=lambda inputs: (("maturin", inputs.get("command") or "build", *split_words(inputs.get("args", ""))),),
)

# Release actions that build the crate: katyo/publish-crates publishes it, upload-rust-binary-action builds a binary.
PUBLISH_CRATES_ACTION = Action(name="katyo/publish-crates", runs=lambda _inputs: (("cargo", "publish"),))
UPLOAD_RUST_BINARY_ACTION = Action(
    name="taiki-e/upload-rust-binary-action", runs=lambda _inputs: (("cargo", "build", "--release"),)
)

CARGO_DENY_ACTION = Action(
    name="EmbarkStudios/cargo-deny-action",
    runs=lambda inputs: (
        ("cargo", "deny", *split_words(inputs.get("arguments", "")), *split_words(inputs.get("command", "check"))),
    ),
)


# A crate root's level for `undocumented_unsafe_blocks`, which makes `unsafe` give a reason (#661).
_UNSAFE_REASONS = re.compile(r"#!\[\s*(deny|forbid|warn)\s*\([^)]*\bclippy::undocumented_unsafe_blocks\b")


def _read_lints(path: str, text: str) -> Iterator[Fact]:
    """clippy's settings: clippy.toml, Cargo.toml's `[lints.clippy]`, or a crate root's level for
    `undocumented_unsafe_blocks`. `[workspace.lints.clippy]` counts in the crates that inherit it."""
    if path.endswith(".rs"):
        return matched_settings("clippy", path, text, {"undocumented_unsafe_blocks": (_UNSAFE_REASONS, None)})
    if PurePosixPath(path).name != "Cargo.toml":
        return toml_settings("clippy", path, text)
    return toml_settings("clippy", path, text, "lints", "clippy")


_CLIPPY_FILES = ("clippy.toml", ".clippy.toml")


def _clippy_reach(path: str, facts: Facts) -> Reached | None:
    """Manifest lints and crate attributes reach their own package; clippy.toml applies by its path."""
    return None if PurePosixPath(path).name in _CLIPPY_FILES else package_reach(path, facts)


CLIPPY_SETTINGS = SettingsReader(
    name="clippy",
    files=(*_CLIPPY_FILES, *CRATE_FILES),
    read=_read_lints,
    read_project=lambda context: inherited_settings(context, "clippy", "clippy"),
)


def _clippy(command: Command, _facts: Facts) -> Run | None:
    """`cargo clippy`, with any toolchain and global options (`cargo +nightly --config ci.toml clippy`)."""
    argv = cargo_argv(resolved(command))
    return analysed() if starts_with(argv, ("cargo", "clippy"), ("cargo-clippy",)) else None


CLIPPY = analyzer(
    name="clippy",
    languages=RUST_LANGUAGE,
    how="cargo clippy",
    analyses=_clippy,
    rules=defined_by(settings=("clippy",), scope=_clippy_reach),
    reads=("clippy",),
)


def _clippy_disabled(setting: Setting) -> Iterator[tuple[str, str]]:
    """The lints `[lints.clippy]` allows (`name = "allow"`, or a table whose `level` is `"allow"`)."""
    if str(setting.value) == "allow":
        yield setting.key.partition(".")[0], GLOBAL


# Which lints find bugs is policy: policy/diagnostics.toml (upstream #440).
CLIPPY_DISABLED = Disabler(tool="clippy", settings="clippy", disabled=_clippy_disabled)
ALLOW_ATTRIBUTE = Marker(
    tool="clippy",
    languages=RUST_LANGUAGE,
    # `#[allow(…)]`, or under a condition: `#[cfg_attr(not(test), allow(…))]` (#821).
    pattern=re.compile(r"#!?\[(?:cfg_attr\(.*?,\s*)?allow\((?P<codes>[^)]*)\)\)?\](?:[^\n]*?//(?P<reason>[^\n]*))?"),
    blanket=re.compile(r"#!\[allow\(\s*warnings\s*\)\]"),
    prefix="clippy::",
    unprefixed="rustc",
)
