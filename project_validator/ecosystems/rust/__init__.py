"""Rust: built with Cargo, judged by the Rust toolchains CI runs."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path

from project_validator.core import Context
from project_validator.ecosystems.model import BuildSystem, Ecosystem, toml_members, toolchain_patterns
from project_validator.facts import Command, resolved
from project_validator.facts.arguments import option_values
from project_validator.facts.axes import versions_axis
from project_validator.facts.dependencies import Dependencies, Lock, PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.expansion import Action, CommandExpander, Expansion, Launched, joined
from project_validator.facts.history import package_version_reader
from project_validator.facts.licenses import declared_license_reader, toml_license
from project_validator.facts.manifests import Unreadable, load_toml, nested, read_toml
from project_validator.facts.outputs import directory_output
from project_validator.facts.shell import split_words
from project_validator.facts.testing import Binder
from project_validator.facts.tools import global_valued_options
from project_validator.facts.versions import declared_version_reader, pinned_file, toml_version


def is_cargo_target(directory: Path) -> bool:
    """Cargo tags its output with CACHEDIR.TAG and, by default, puts it in `target/` beside `Cargo.toml`."""
    return (directory / "CACHEDIR.TAG").is_file() or (
        directory.name == "target" and (directory.parent / "Cargo.toml").is_file()
    )


_CARGO_BUILDS = (("build",), ("test",), ("run",), ("nextest", "run"))


def _built(command: Command) -> tuple[str, ...] | None:
    """The arguments of cargo build, test, run or nextest run, after cargo's global options; None for another."""
    argv = cargo_argv(resolved(command))
    return argv if argv[:1] == ("cargo",) and any(argv[1 : 1 + len(sub)] == sub for sub in _CARGO_BUILDS) else None


def cargo_build_types(command: Command) -> frozenset[str]:
    """The profile cargo build, test, run or nextest uses: release (`--release`), else debug; none for another."""
    if (argv := _built(command)) is None:
        return frozenset()
    profiles = option_values(argv, "--profile")
    if "--release" in argv or "release" in profiles:
        return frozenset({"release"})
    return frozenset() if profiles else frozenset({"debug"})


def cargo_profile_build_types(command: Command, read: Callable[[str], str | None]) -> frozenset[str]:
    """A custom profile's build type (`--profile fast`): that of the built-in profile it `inherits` in Cargo.toml."""
    if (argv := _built(command)) is None or not (profiles := option_values(argv, "--profile")):
        return frozenset()
    if (text := read(joined(command.directory, "Cargo.toml"))) is None:
        return frozenset()
    declared = nested(read_toml(text), "profile")  # None when it does not parse: the build type is unknown
    # Each profile inherits from the one it names, until a built-in one; a missing or looping chain is none.
    name: object = profiles[0]
    seen: set[str] = set()
    while isinstance(declared, dict) and isinstance(name, str) and name not in _BUILT_IN_PROFILES.keys() | seen:
        seen.add(name)
        found = declared.get(name)
        name = found.get("inherits") if isinstance(found, dict) else None
    return (
        frozenset({_BUILT_IN_PROFILES[name]}) if isinstance(name, str) and name in _BUILT_IN_PROFILES else frozenset()
    )


_BUILT_IN_PROFILES = {"release": "release", "bench": "release", "dev": "debug", "test": "debug"}
RUST_LANGUAGE = frozenset({"Rust"})

# One of cargo's toolchain or global options before its subcommand.
CARGO_OPTIONS = r"(?:\+\S+|--config[=\s]\S+|-Z\s*\S+|-C\s+\S+|--color[=\s]\S+|--locked|--frozen|--offline|-[qv]+)"
_CARGO_OPTION = re.compile(CARGO_OPTIONS)


def cargo_argv(argv: tuple[str, ...]) -> tuple[str, ...]:
    """A cargo command without toolchain and global options (`cargo +nightly --config x clippy` is `cargo clippy`).
    One moved with `-C sub` stays as it is: it runs as the command CARGO_DIRECTORY gives, in `sub` (#967)."""
    if argv[:1] != ("cargo",):
        return argv
    valued, words = _global_options(argv)
    return argv if "-C" in valued else ("cargo", *words)


def _global_options(argv: tuple[str, ...]) -> tuple[dict[str, str], tuple[str, ...]]:
    """A cargo command's global options that take a value, and the words after its global options."""
    words, found = list(argv[1:]), {}
    while words and _CARGO_OPTION.fullmatch(words[0]):
        words.pop(0)
    valued = global_valued_options()["cargo"]
    while words and (option := _valued(words[0], valued)):
        name, value = option
        if value is None:
            if len(words) < 2:
                break
            value = words.pop(1)
        found[name] = value
        words.pop(0)
        while words and _CARGO_OPTION.fullmatch(words[0]):
            words.pop(0)
    return found, tuple(words)


def _valued(word: str, valued: Iterable[str]) -> tuple[str, str | None] | None:
    """`word` as one of the `valued` options and its value: `-C sub`'s (None: the next word's) or `-Csub`'s; None if
    it is none of them. `--config=x` and `-Zx` are one word CARGO_OPTIONS reads."""
    for name in valued:
        if word == name:
            return name, None
        if len(name) == 2 and word[:2] == name and word[2:]:
            return name, word[2:]
    return None


def _cargo_directory(command: Command, _: Context) -> list[Expansion] | None:
    """`cargo -C sub test` runs `cargo test` in `sub`, as `cd sub && cargo test` does (#967)."""
    argv = resolved(command)
    if argv[:1] != ("cargo",):
        return None
    valued, words = _global_options(argv)
    return [Launched(argv=("cargo", *words), directory=valued["-C"])] if "-C" in valued else None


CARGO_DIRECTORY = CommandExpander(name="cargo -C", expand=_cargo_directory)


def cargo_subcommand(command: Command, name: str) -> tuple[str, ...] | None:
    """The subcommand `name` and its arguments, if `command` runs it (`cargo +nightly --locked fuzz run t`), else
    None."""
    argv = cargo_argv(resolved(command))
    return argv[1:] if argv[:2] == ("cargo", name) else None


def _cargo_package(text: str) -> bool:
    """Whether a nested Cargo.toml is its own project (a package or workspace), not just shared member settings."""
    return bool(re.search(r"^\[(package|workspace)\]", text, re.MULTILINE))


def _scopes(manifest: dict[str, object]) -> list[object]:
    """Where a Cargo.toml's dependency tables are: the top, and each `[target.'cfg(...)']`."""
    targets = manifest.get("target")
    return [manifest, *targets.values()] if isinstance(targets, dict) else [manifest]


def _path_dependencies(text: str) -> tuple[str, ...]:
    """The directories of path dependencies in any of a Cargo.toml's dependency tables.

    None when it does not parse: units carry no unknown, and `CARGO_MANIFESTS` reports the file as unknown."""
    manifest = read_toml(text)
    if isinstance(manifest, Unreadable):
        return ()
    holders = _scopes(manifest)
    kinds = ("dependencies", "dev-dependencies", "build-dependencies")
    tables = [holder.get(kind) for holder in holders if isinstance(holder, dict) for kind in kinds]
    specs = (spec for table in tables if isinstance(table, dict) for spec in table.values() if isinstance(spec, dict))
    return tuple(dict.fromkeys(spec["path"] for spec in specs if isinstance(spec.get("path"), str)))


CARGO = BuildSystem(
    name="Cargo",
    files=("Cargo.toml",),
    languages=RUST_LANGUAGE,
    is_build_tree=is_cargo_target,
    build_types=cargo_build_types,
    configured_build_types=cargo_profile_build_types,
    members=toml_members("workspace"),
    standalone=_cargo_package,
    path_dependencies=_path_dependencies,
)


_RUST_VERSION = r"(stable|beta|nightly|\d+\.\d+(?:\.\d+)?)"


RUST_TOOLCHAINS = versions_axis("Rust toolchain", "Rust", RUST_LANGUAGE, compiled=True)


CARGO_AUDIT_ACTIONS = tuple(
    Action(name=name, runs=lambda _inputs: (("cargo", "audit"),))
    for name in ("rustsec/audit-check", "actions-rust-lang/audit")
)


def _cargo_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """actions-rs/cargo runs `cargo +<toolchain> <command> <args>` (or cross with `use-cross`); no command, no run."""
    command = inputs.get("command", "")
    if not command:
        return ()
    program = "cross" if inputs.get("use-cross", "").strip().lower() == "true" else "cargo"
    toolchain = (f"+{inputs['toolchain']}",) if inputs.get("toolchain") else ()
    return ((program, *toolchain, command, *split_words(inputs.get("args", ""))),)


CARGO_ACTION = Action(name="actions-rs/cargo", runs=_cargo_action)


TARGET_DIRECTORY = directory_output("target", languages=RUST_LANGUAGE, rooted=True, hint="consider ignoring /target")


CARGO_LICENSE = declared_license_reader(
    name="Cargo.toml license", files=("Cargo.toml",), languages=RUST_LANGUAGE, declared=toml_license("package")
)
RUST_VERSION = declared_version_reader(
    name="Cargo.toml rust-version",
    files=("Cargo.toml",),
    language="Rust",
    declares=toml_version(("package", "rust-version"), ("workspace", "package", "rust-version")),
)


CARGO_VERSION = package_version_reader(
    name="Cargo.toml version",
    files=("Cargo.toml",),
    declares=toml_version(("package", "version"), ("workspace", "package", "version")),
)
_TOOLCHAIN_CHANNEL = toml_version(("toolchain", "channel"), pinned=True)


def _rust_toolchain(text: str) -> Iterator[tuple[str, bool]]:
    """`rust-toolchain`: a `[toolchain]` table, or (older form) the channel alone."""
    try:
        yield from _TOOLCHAIN_CHANNEL(text)
    except ValueError:
        yield from pinned_file(text)


RUST_TOOLCHAIN = declared_version_reader(
    name="rust-toolchain", files=("rust-toolchain.toml", "rust-toolchain"), language="Rust", declares=_rust_toolchain
)


DEPENDENCY_TABLES = ("dependencies", "dev-dependencies", "build-dependencies")


def _cargo_declares(_path: str, text: str) -> bool:
    """Whether a Cargo.toml (crate or workspace) declares dependencies."""
    manifest = load_toml(text)
    workspace = manifest.get("workspace")
    tables = [manifest.get(table) for table in DEPENDENCY_TABLES]
    return any(tables) or (isinstance(workspace, dict) and bool(workspace.get("dependencies")))


def _named(table: object) -> Iterator[str]:
    """The dependencies a table names, except path dependencies."""
    for name, value in table.items() if isinstance(table, dict) else ():
        if not (isinstance(value, dict) and "path" in value):
            yield name


def _cargo_dependencies(_path: str, text: str) -> Dependencies:
    """A crate's and workspace's dependencies for every target; dev-dependencies are development ones."""
    manifest = load_toml(text)
    direct: list[str] = []
    development: list[str] = []
    for scope in _scopes(manifest):
        if isinstance(scope, dict):
            direct += _named(scope.get("dependencies"))
            direct += _named(scope.get("build-dependencies"))
            development += _named(scope.get("dev-dependencies"))
    workspace = manifest.get("workspace")
    if isinstance(workspace, dict):
        direct += _named(workspace.get("dependencies"))
    return direct, development


CARGO_MANIFESTS = manifest_reader(
    name="Cargo dependencies",
    manager="Cargo",
    files=("Cargo.toml",),
    declares=_cargo_declares,
    lists=_cargo_dependencies,
    application=lambda _path, text: "[[bin]]" in text,
)


# A crate with a binary target (src/main.rs, or src/bin/) is an application.
CARGO_BINARIES = manifest_reader(
    name="Cargo binaries",
    manager="Cargo",
    files=("src/main.rs", "src/bin/*.rs"),
    declares=lambda _path, _text: False,
    application=lambda _path, _text: True,
)


def _pyo3_builds(text: str) -> bool:
    """Whether a crate (not a workspace's shared versions) depends on PyO3, so builds a Python module."""
    manifest = load_toml(text)
    names = (
        name for scope in _scopes(manifest) if isinstance(scope, dict) for name in _named(scope.get("dependencies"))
    )
    return isinstance(manifest.get("package"), dict) and "pyo3" in names


def _pyo3_module(text: str) -> str | None:
    """The module a PyO3 crate builds: its library name, else its package name with `-` as `_`."""
    manifest = load_toml(text)
    library, package = manifest.get("lib"), manifest.get("package")
    name = library.get("name") if isinstance(library, dict) else None
    if name is None and isinstance(package, dict) and isinstance(package.get("name"), str):
        name = package["name"].replace("-", "_")
    return name if isinstance(name, str) else None


# A PyO3 crate is a Python module, so the Python tests importing it test its Rust (upstream #526).
PYO3 = Binder(manager="Cargo", language="Rust", host="Python", builds=_pyo3_builds, module=_pyo3_module)


CARGO_LOCK = lockfile_reader(manager="Cargo", files=("Cargo.lock",))


# A binary's builds should be reproducible, so it commits Cargo.lock; a library's users resolve their own.
CARGO_PACKAGES = PackageManager(
    name="Cargo",
    languages=RUST_LANGUAGE,
    lock=Lock.APPLICATIONS,
    applications_by_default=False,
    lock_hint="commit Cargo.lock, so the binary is always built with the dependencies it was tested with",
)


CLIPPY_ACTIONS = tuple(
    Action(name=name, runs=lambda _inputs: (("cargo", "clippy"),))
    for name in ("actions-rs/clippy-check", "giraffate/clippy-action", "clechasseur/rs-clippy-check")
)


RUST = Ecosystem(
    label="Rust",
    links={"Rust": "https://www.rust-lang.org/"},
    languages=RUST_LANGUAGE,
    build_systems=(CARGO,),
    source_suffixes={".rs": "Rust"},
    toolchain=toolchain_patterns(
        "Rust",
        images=("rust",),
        more=(
            rf"\brust-toolchain@{_RUST_VERSION}",
            # rust-toolchain's `toolchain:` input, not a cache key's `…-toolchain-9.14.1`.
            rf"\btoolchain[\"']?\s*:\s*[\"']?{_RUST_VERSION}",
            rf"\bcargo\s+\+{_RUST_VERSION}",
            rf"\brustup\s+(?:default|toolchain\s+install|install)\s+{_RUST_VERSION}",
        ),
        programs=("cargo", "rustup", "rustc"),
        # rustup uses the toolchain these name for any cargo command that names none.
        pinned_by=(
            ("rust-toolchain.toml", re.compile(r"^\s*channel\s*=\s*[\"']([^\"']+)[\"']", re.MULTILINE)),
            ("rust-toolchain", re.compile(r"^\s*(?:channel\s*=\s*[\"'])?([\w.-]+)", re.MULTILINE)),
        ),
    ),
)
