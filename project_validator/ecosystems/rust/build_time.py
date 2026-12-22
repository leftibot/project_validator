"""Rust code that runs in the compiler or the build (docs/rules.md section 4; #878): build scripts (`build.rs`, or
`package.build`), `proc-macro = true` crates, and the in-repo crates only those depend on (as dependencies, or any
crate as a build-dependency). `sanitizers` skips it (`policy/skipped_files.toml`)."""

from __future__ import annotations

import posixpath
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from project_validator.core import Project
from project_validator.facts import Facts
from project_validator.facts.manifests import Unreadable, read_toml
from project_validator.facts.paths import directory_of
from project_validator.facts.skipped import SkippableReader
from project_validator.facts.structure import BuildFile, SourceFile

_RUNTIME, _BUILD = ("dependencies", "dev-dependencies"), ("build-dependencies",)


@dataclass(frozen=True, slots=True)
class _Crate:
    directory: str
    proc_macro: bool
    build_script: str | None
    # Its binaries' files, which run as programs, not in the build: `src/main.rs`, `src/bin/`, and `[[bin]]` paths.
    binaries: tuple[str, ...]
    # The in-repo crates it depends on: at run time (dev-dependencies too: tests run them), and from its build script.
    runtime: frozenset[str]
    build: frozenset[str]


def _table(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _scopes(manifest: dict[str, object]) -> list[dict[str, object]]:
    """The top of a manifest and each `[target.'cfg(...)']`, where dependency tables are."""
    return [manifest, *(_table(scope) for scope in _table(manifest.get("target")).values())]


def _join(directory: str, path: str) -> str:
    return posixpath.normpath(posixpath.join(directory, path))


def _path(spec: object) -> str | None:
    """The directory a dependency's `path` names, or None."""
    path = _table(spec).get("path")
    return path if isinstance(path, str) else None


def _paths(
    manifest: dict[str, object], directory: str, kinds: tuple[str, ...], shared: dict[str, str]
) -> frozenset[str]:
    """The directories of the path dependencies of `kinds`; `workspace = true` ones through the workspace's `shared`."""
    found: set[str] = set()
    for scope in _scopes(manifest):
        for kind in kinds:
            for name, spec in _table(scope.get(kind)).items():
                if (path := _path(spec)) is not None:
                    found.add(_join(directory, path))
                elif _table(spec).get("workspace") is True and name in shared:
                    found.add(shared[name])
    return frozenset(found)


def _shared(directory: str, workspaces: dict[str, dict[str, str]]) -> dict[str, str]:
    """The path dependencies `[workspace.dependencies]` of the nearest workspace at or above `directory` gives."""
    return next(
        (
            workspaces[parent]
            for parent in (directory, *map(str, PurePosixPath(directory).parents))
            if parent in workspaces
        ),
        {},
    )


def _workspaces(manifests: dict[str, dict[str, object]]) -> dict[str, dict[str, str]]:
    """Each workspace's shared path dependencies, by its directory."""
    return {
        directory: {
            name: _join(directory, path)
            for name, spec in _table(workspace.get("dependencies")).items()
            if (path := _path(spec)) is not None
        }
        for directory, manifest in manifests.items()
        if isinstance(workspace := manifest.get("workspace"), dict)
    }


def _build_script(project: Project, directory: str, package: dict[str, object]) -> str | None:
    """A crate's build script: `package.build`, else `build.rs` when present; none for `build = false`."""
    build = package.get("build", True)
    if isinstance(build, str):
        return _join(directory, build)
    default = _join(directory, "build.rs")
    return default if build is True and project.exists(default) else None


def _binaries(manifest: dict[str, object], directory: str) -> tuple[str, ...]:
    """A crate's binary targets: the default `src/main.rs` and `src/bin/` (a folder ends in `/`), and `[[bin]]`
    paths."""
    bins = manifest.get("bin")
    named = (path for target in (bins if isinstance(bins, list) else ()) if (path := _path(target)) is not None)
    return (
        _join(directory, "src/main.rs"),
        _join(directory, "src/bin") + "/",
        *(_join(directory, path) for path in named),
    )


def _binary(path: str, crate: _Crate) -> bool:
    return any(path == binary or (binary.endswith("/") and path.startswith(binary)) for binary in crate.binaries)


def _crates(project: Project, facts: Facts) -> dict[str, _Crate]:
    """The readable crates (manifests with `[package]`), by directory."""
    manifests: dict[str, dict[str, object]] = {}
    for build in facts.of(BuildFile):
        if PurePosixPath(build.origin.path).name == "Cargo.toml" and not isinstance(
            manifest := read_toml(project.read_text(build.origin.path)), Unreadable
        ):
            manifests[directory_of(build.origin.path)] = manifest
    workspaces = _workspaces(manifests)
    crates: dict[str, _Crate] = {}
    for directory, manifest in manifests.items():
        if isinstance(package := manifest.get("package"), dict):
            lib, shared = _table(manifest.get("lib")), _shared(directory, workspaces)
            crates[directory] = _Crate(
                directory=directory,
                proc_macro=lib.get("proc-macro", lib.get("proc_macro")) is True,
                build_script=_build_script(project, directory, package),
                binaries=_binaries(manifest, directory),
                runtime=_paths(manifest, directory, _RUNTIME, shared),
                build=_paths(manifest, directory, _BUILD, shared),
            )
    return crates


def build_time_crates(crates: dict[str, _Crate]) -> frozenset[str]:
    """The proc-macro crates, and the crates whose in-repo users all use them at build time: as a build-dependency,
    or being build-time themselves."""
    found = {directory for directory, crate in crates.items() if crate.proc_macro}
    # Each round adds a crate or ends, so there are no more rounds than crates.
    for _ in crates:
        more = {
            directory
            for directory in crates.keys() - found
            if (users := [crate for crate in crates.values() if directory in crate.runtime | crate.build])
            and all(user.directory in found or directory not in user.runtime for user in users)
        }
        if not more:
            break
        found |= more
    return frozenset(found)


def _owner(path: str, crates: dict[str, _Crate]) -> str | None:
    """The innermost crate holding `path`."""
    return next((crate for crate in map(str, PurePosixPath(path).parents) if crate in crates), None)


def build_time_files(project: Project, facts: Facts) -> Iterator[str]:
    """The Rust files that run in the compiler or the build: build scripts, and the build-time crates' files but
    their binaries'."""
    crates = _crates(project, facts)
    scripts = {crate.build_script for crate in crates.values() if crate.build_script}
    built = build_time_crates(crates)
    for source in facts.where(SourceFile, language="Rust"):
        owner = _owner(source.path, crates)
        if source.path in scripts or (owner in built and not _binary(source.path, crates[owner])):
            yield source.path


BUILD_TIME = SkippableReader(kind="build-time", files=build_time_files)

__all__ = ["BUILD_TIME", "build_time_crates", "build_time_files"]
