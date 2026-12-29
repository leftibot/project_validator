"""What git tracks: untracked project files, and tracked files that are build outputs."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from emptyproof import policy_tables
from emptyproof.core import Project
from emptyproof.facts import Fact, Origin
from emptyproof.facts.outputs import BuildOutput, CommittedOutput
from emptyproof.facts.roles import role


@dataclass(frozen=True, slots=True, kw_only=True)
class Untracked(Fact):
    """A project file that git does not track, so others who check out the project do not get it.

    Outside a git checkout every file counts as tracked.
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class RepositoryFiles(Fact):
    """Every file git tracks in the project: what a CI job starts with.

    Outside a git checkout, every file. A run given a path not here, nor made by an earlier step, checks nothing
    (upstream #476).
    """

    paths: frozenset[str]


def repository_facts(project: Project, outputs: Iterable[BuildOutput]) -> Iterator[Fact]:
    """Tracked files, untracked files, and each tracked build output (once per output that names it)."""
    tracked = project.tracked_files()
    yield RepositoryFiles(origin=Origin(path="."), paths=frozenset(tracked))
    tracked_set = set(tracked)
    yield from (Untracked(origin=Origin(path=path)) for path in project.files() if path not in tracked_set)
    outputs = tuple(outputs)
    names = frozenset(PurePosixPath(path).name for path in tracked)
    found = dict.fromkeys(
        CommittedOutput(origin=Origin(path=artifact), output=output.name, languages=output.languages)
        for path in tracked
        for output in outputs
        if (artifact := output.artifact(path)) and output.has_its_source(artifact, names)
    )
    judge = _Judge(project, tracked)
    yield from (fact for fact in found if judge.output(fact))


# Roles whose files are kept on purpose (test fixtures, docs samples). Not examples: Java's `com/example/` reads as one.
_KEPT = frozenset({"test", "docs"})
# Files that only keep a directory in git.
_PLACEHOLDERS = frozenset({".keep", ".gitkeep", ".gitignore", ".keepme", ".placeholder", ".empty"})
# Documents a source directory may hold (a README).
_DOCUMENTS = frozenset({".md", ".markdown", ".rst", ".txt", ".adoc"})
# Formats tools write into their outputs (package_config.json, project.assets.json).
_WRITTEN_BY_TOOLS = frozenset({"JSON"})
# Source trees, where an output-named folder is a module (policy/roles.toml).
_SOURCE_ROOTS = frozenset(policy_tables.load("roles")["source_roots"]["holding_modules"])
# Tool settings committed on purpose in an output-like directory (Bundler's `.bundle/config`).
_SETTINGS = ("/.bundle/config",)
# What a build writes into an output directory when not the language's sources: `python -m build` writes only
# archives to dist/, never a `.py`.
_WRITTEN = {("Python", "dist"): (".whl", ".gz", ".zip", ".egg", ".tar")}
_OWNED, _FOREIGN, _UNKNOWN = "owned", "foreign", "unknown"
# Media in a source directory: binary, but not build output.
_MEDIA = frozenset({".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".bmp", ".pdf", ".mp4", ".ogv"})
_MEDIA |= {".woff", ".woff2", ".ttf", ".otf"}
# Binary output suffixes; a text file with one (a shell wrapper named dune.exe) is not an output.
_BINARIES = frozenset({".exe", ".test", ".o", ".obj", ".class", ".so", ".dll", ".dylib", ".a", ".lib", ".pyc"})


class _Judge:
    """Whether a tracked path a build output names really is one, by its contents."""

    def __init__(self, project: Project, tracked: list[str]) -> None:
        from emptyproof.ecosystems import registered
        from emptyproof.facts.structure import source_languages  # structure reads the profiles
        from emptyproof.project_map import build_files

        self.project, self.tracked, self.language = project, tracked, source_languages()
        self.incidental = frozenset().union(*(found.languages for found in registered() if found.incidental))
        known = build_files()
        self.builds = {build for path in tracked for build, _system in known.matches(path, project.read_text)}

    def output(self, fact: CommittedOutput) -> bool:
        path = fact.origin.path
        directory = path.endswith("/")
        if role(path.rstrip("/"), directory=directory) in _KEPT or self._among_sources(path):
            return False
        return self._generated(path, fact.languages) if directory else self._binary(path)

    def _among_sources(self, path: str) -> bool:
        """Whether a directory output sits inside a source tree (lib/src/build/) rather than beside a build file
        (src/App/obj/ beside App.csproj), where builds write theirs."""
        if not path.endswith("/"):
            return False
        parent = PurePosixPath(path.rstrip("/")).parent
        beside = any(PurePosixPath(build.rstrip("/")).parent == parent for build in self.builds)
        return not beside and any(part in _SOURCE_ROOTS for part in parent.parts)

    def _generated(self, directory: str, languages: frozenset[str]) -> bool:
        """Whether a directory is a build output.

        It is not if it holds only documents or other-language sources (a bin/ of shell scripts beside a Go module),
        or only placeholders and committed settings. Files of no known language decide nothing.
        """
        inside = [path for path in self.tracked if path.startswith(directory)]
        kept = [
            path
            for path in inside
            if PurePosixPath(path).name not in _PLACEHOLDERS and not f"/{path}".endswith(_SETTINGS)
        ]
        if not kept:
            return not inside
        written = next(
            (
                suffixes
                for (language, name), suffixes in _WRITTEN.items()
                if language in languages and directory.rstrip("/").endswith(name)
            ),
            None,
        )
        found = {self._kind(path, languages, written) for path in kept}
        return _OWNED in found or _FOREIGN not in found

    def _kind(self, path: str, languages: frozenset[str], written: tuple[str, ...] | None) -> str:
        """Whether a file is written by the output's build (owned), a document or other-language source (foreign), or
        unknown."""
        file = PurePosixPath(path)
        if written is not None and file.name.lower().endswith(written):
            return _OWNED
        if file.suffix.lower() in _DOCUMENTS:
            return _FOREIGN
        language = self.language(path) or self._script(path)
        if language is None or language in self.incidental:
            return _OWNED if file.suffix.lower() not in _MEDIA and self._holds_binary(path) else _UNKNOWN
        if written is None and (language in languages or language in _WRITTEN_BY_TOOLS):
            return _OWNED
        return _FOREIGN

    def _script(self, path: str) -> str | None:
        """The language of a suffixless script, by its shebang."""
        if PurePosixPath(path).suffix:
            return None
        from emptyproof.ecosystems.shell import SHELL
        from emptyproof.tools.shell_scripts import SHELLS, interpreter

        head = self.project.read_head(path, 160)  # pragma: no mutate (a cap on what is read: any shebang fits)
        return SHELL if interpreter(head) in SHELLS else None

    def _binary(self, path: str) -> bool:
        if PurePosixPath(path).suffix.lower() not in _BINARIES:
            return True
        return not self.project.read_bytes(path)[:1] or self._holds_binary(path)

    def _holds_binary(self, path: str) -> bool:
        return b"\0" in self.project.read_bytes(path)[:8192]
