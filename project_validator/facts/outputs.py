"""Build outputs (`target/`, `__pycache__/`, object files): what version control must ignore and never track.

Profiles and build systems define `BuildOutput`s; ignore files give `IgnoreEntry` facts; tracked outputs are
`CommittedOutput` facts (see `project_validator.facts.repository`).
"""

from __future__ import annotations

import enum
import re
from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from project_validator import gitignore
from project_validator.components import known
from project_validator.facts import Fact
from project_validator.facts.paths import directory_of


class Syntax(enum.StrEnum):
    GLOB = "glob"
    REGEX = "regex"


@dataclass(frozen=True, slots=True, kw_only=True)
class IgnoreEntry(Fact):
    """An ignore file entry, as written and as a pattern in its syntax.

    A rooted glob `pattern` starts with "/", as in a .gitignore.
    """

    written: str
    pattern: str
    syntax: Syntax


@dataclass(frozen=True, slots=True, kw_only=True)
class EmptyIgnoreFile(Fact):
    """An ignore file with no patterns, so it ignores nothing (upstream #480)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CommittedOutput(Fact):
    """A tracked file or directory that is a build output.

    A directory's path ends in "/" and is the outermost one tracked.
    """

    output: str
    languages: frozenset[str]


def _regex_matches_any(pattern: str, paths: Iterable[str]) -> bool:
    try:
        compiled = re.compile(pattern)
    except re.error:
        return False
    return any(compiled.search(path) for path in paths)


_SOURCE_DIRECTORY = "source"


def _placed(path: str, directory: str) -> str:
    return path if directory in ("", ".") else f"{directory.rstrip('/')}/{path}"


@dataclass(frozen=True, slots=True, kw_only=True)
class BuildOutput:
    """A build output that `languages` (optionally only with `build_systems`) write, and must never be committed.

    A glob entry ignores it when `globs` matches it whole; a regex when it matches one of `paths`. `artifacts`
    recognise it among tracked files, except names in `not_artifacts` (Go's `go.mod` is not a Fortran module).
    `contained_by` build systems write it inside their own output (Maven: target/). A project built only with
    `not_by` build systems does not write it (upstream #484). A unit with a `source/` directory (Sphinx's separate
    layout) has its output at `separate_build` beside it.
    """

    name: str
    languages: frozenset[str]
    globs: re.Pattern[str]
    paths: tuple[str, ...]
    hint: str
    artifacts: tuple[str, ...] = ()
    not_artifacts: tuple[str, ...] = ()
    build_systems: frozenset[str] = frozenset()
    contained_by: frozenset[str] = frozenset()
    not_by: frozenset[str] = frozenset()
    separate_build: tuple[str, ...] = ()
    # Suffixes of the sources a file output is named after (`main.aux` after `main.tex`): a file with the output's
    # suffix and no such source is something else (upstream #785).
    named_after: tuple[str, ...] = ()

    def ignored_by(self, entry: IgnoreEntry, units: Iterable[str] = (".",), sources: Iterable[str] = ()) -> bool:
        """Whether `entry` ignores the output: matching `globs`, or ignoring it in one of `units` or, for a file output
        (`*.elc`), beside one of `sources`."""
        if entry.syntax is Syntax.REGEX:
            return _regex_matches_any(entry.pattern, self.paths)
        if self.globs.fullmatch(entry.pattern) is not None:
            return True
        return any(gitignore.ignores(entry.pattern, path) for path in self._placed(units, sources))

    def _placed(self, units: Iterable[str], sources: Iterable[str]) -> list[str]:
        """The output's paths in each unit and, for a file output, beside each source directory. A path inside an output
        directory (`compiled/main_rkt.zo`) is skipped: the directory covers it."""
        folders = [path for path in self.paths if path.endswith("/")]
        whole = [
            path for path in self.paths if not any(path != folder and path.startswith(folder) for folder in folders)
        ]
        files = [path for path in whole if "/" not in path and f"{path}/" not in self.paths]
        units = tuple(units)
        in_units = [_placed(path, unit) for unit in units for path in whole]
        return (
            in_units
            + self._beside_sources(units)
            + [_placed(path, directory) for directory in sources for path in files]
        )

    def _beside_sources(self, units: tuple[str, ...]) -> list[str]:
        """The output's paths beside each `source/` unit (see `separate_build`)."""
        return [
            _placed(path, directory_of(unit))
            for unit in units
            if PurePosixPath(unit).name == _SOURCE_DIRECTORY
            for path in self.separate_build
        ]

    def artifact(self, path: str) -> str | None:
        """The build output `path` is or is inside, per `artifacts`; None if none.

        A glob without a slash names a file anywhere; ending in a slash, a directory anywhere; also starting with a
        slash, a top-level directory. A file in an output directory gives the outermost such directory.
        """
        parts = PurePosixPath(path).parts
        directories = [glob for glob in self.artifacts if glob.endswith("/")]
        for depth, part in enumerate(parts[:-1]):
            if any(fnmatchcase(part, glob.strip("/")) for glob in directories if depth == 0 or glob[0] != "/"):
                return "/".join(parts[: depth + 1]) + "/"
        files = (glob for glob in self.artifacts if not glob.endswith("/"))
        if parts[-1] in self.not_artifacts:
            return None
        return path if any(fnmatchcase(parts[-1], glob) for glob in files) else None

    def has_its_source(self, artifact: str, names: frozenset[str]) -> bool:
        """Whether one of the files `names` is a source the file `artifact` is named after, where it has to be
        (`named_after`)."""
        if not self.named_after:
            return True
        name = PurePosixPath(artifact).name
        stems = [name.removesuffix(glob.removeprefix("*")) for glob in self.artifacts if fnmatchcase(name, glob)]
        return any(stem + suffix in names for stem in stems for suffix in self.named_after)


def ignored_at_top_level(names: str) -> re.Pattern[str]:
    """Globs that ignore one of `names` at the repository top, as a directory or with its contents."""
    return re.compile(rf"(?:\*\*/|/)?(?:{names})(?:/\**)?", re.IGNORECASE)


def directories(*names: str) -> tuple[str, ...]:
    """Each of `names` as a path and as a directory (`name/`)."""
    return tuple(path for name in names for path in (name, f"{name}/"))


def directory_output(
    directory: str,
    *,
    languages: frozenset[str],
    build_systems: frozenset[str] = frozenset(),
    also: tuple[str, ...] = (),
    artifacts: tuple[str, ...] = (),
    rooted: bool = False,
    name: str = "",
    hint: str = "",
) -> BuildOutput:
    """The commonest build output: a top-level `directory` (`target`, `build`); `also` extends the hint and
    `artifacts` the tracked-file patterns, after the directory itself (`/target/` when `rooted`). `name` and `hint`
    replace the usual wording (#913)."""
    return BuildOutput(
        name=name or f"the {directory} directory",
        languages=languages,
        build_systems=build_systems,
        globs=ignored_at_top_level(re.escape(directory)),
        paths=directories(directory),
        hint=hint or f"consider ignoring {' and '.join((f'{directory}/', *also))}",
        artifacts=(f"/{directory}/" if rooted else f"{directory}/", *artifacts),
    )


def known_build_outputs() -> tuple[BuildOutput, ...]:
    """Every build output defined by the build systems, shared tools or profiles."""
    return known(BuildOutput)


def outputs_of(language: str, build_systems: frozenset[str], outputs: Iterable[BuildOutput]) -> tuple[BuildOutput, ...]:
    """The build outputs of `language` with `build_systems`: those of the build systems used, and the language's own,
    except where `contained_by` or `not_by` rule them out."""
    found = [
        output
        for output in outputs
        if language in output.languages
        and not output.contained_by & build_systems
        and not (build_systems and build_systems <= output.not_by)
    ]
    return tuple(output for output in found if not output.build_systems or output.build_systems & build_systems)


__all__ = [
    "BuildOutput",
    "CommittedOutput",
    "EmptyIgnoreFile",
    "IgnoreEntry",
    "Syntax",
    "directories",
    "directory_output",
    "ignored_at_top_level",
    "known_build_outputs",
    "outputs_of",
]
