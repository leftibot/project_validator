"""Core types shared by the validator, its checks and its CI providers."""

from __future__ import annotations

import enum
import math
import os
import shutil
import subprocess
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, cast

from project_validator import policy_tables
from project_validator.named import Named
from project_validator.remote import is_remote

if TYPE_CHECKING:
    from project_validator.ci import CiAnalysis, CiFile, CiProvider
    from project_validator.ci.defunct import CiCurrency
    from project_validator.facts import Facts, Origin
    from project_validator.project_map import ProjectStructure


class Status(enum.StrEnum):
    PASS = "PASS"  # noqa: S105 - a result status, not a password
    WARN = "WARN"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"
    SKIP = "SKIP"

    @property
    def severity(self) -> int:
        """How bad the status is, for the worst of several to win: SKIP < PASS < WARN < UNKNOWN < FAIL: a defect the
        repository shows is FAIL, whatever is unknown (#929)."""
        return _SEVERITY.index(self)


_SEVERITY = (Status.SKIP, Status.PASS, Status.WARN, Status.UNKNOWN, Status.FAIL)


def worst(statuses: Iterable[Status]) -> Status:
    """The worst of `statuses` by `Status.severity`, SKIP when there are none (#914)."""
    return max(statuses, key=lambda status: status.severity, default=Status.SKIP)


@dataclass(frozen=True, slots=True, kw_only=True)
class Cause:
    """A row of the cause table (`policy/causes.toml`, #931): what a line lands on, with its status and value, and the
    ledger's heading and fix. A ledger row is booked by the ledger alone, never a line's cause."""

    name: str
    kind: str
    title: str
    fix: str
    status: Status | None = None
    value: float = 1.0


CAUSES: Mapping[str, Cause] = {
    name: Cause(
        name=name,
        kind=row["kind"],
        title=row["title"],
        fix=row["fix"],
        status=Status(row["status"].upper()) if "status" in row else None,
        value=row.get("value", 1.0),
    )
    for name, row in policy_tables.load("causes").items()
}
# A result's lines by cause, each a share of the lines it judges (#930): a line all of whose causes pass names none.
type Histogram = tuple[tuple[tuple[str, ...], float], ...]


def _line_cause(name: str) -> Cause:
    found = CAUSES[name]
    if found.status is None:
        raise ValueError(f"{name!r} is booked by the ledger, not a line's cause")
    return found


def worth(causes: tuple[str, ...]) -> float:
    """What a line with these causes is worth: the product of its causes' values."""
    return math.prod(_line_cause(cause).value for cause in causes)


def status_of(causes: tuple[str, ...]) -> Status:
    """A line's status: the worst of its causes'; PASS when it names none."""
    return max((_line_cause(cause).status or Status.PASS for cause in causes), key=_SEVERITY.index, default=Status.PASS)


def histogram_of(status: Status, share: float, floor: float, causes: tuple[str, ...]) -> Histogram:
    """The lines of a result by cause, from its status, `share`, `floor` and `causes` (#930, #931): `floor` is the share
    of its lines that pass whole (a FAIL's or UNKNOWN's runs read, a WARN's code gated before merge), `share` how far it
    reaches; between them its lines land on `causes` (a FAIL's: absent unless it names another); the rest is absent,
    or for an UNKNOWN not known, beside what it lifts or lowers. A SKIP judges no line."""
    if status is Status.SKIP:
        return ()
    parts: Histogram
    if status is Status.PASS:
        parts = (((), share), (("absent",), 1.0 - share))
    elif status is Status.WARN:
        parts = (((), floor), (causes, share - floor), (("absent",), 1.0 - share))
    elif status is Status.UNKNOWN:
        parts = (((), floor), ((*causes, "unknown"), 1.0 - floor))
    else:
        parts = (((), floor), (causes or ("absent",), 1.0 - floor))
    return tuple((found, lines) for found, lines in parts if lines > 0)


def scaled(histogram: Histogram, part: float) -> Histogram:
    """`histogram` as `part` of a larger one's lines (#937)."""
    return tuple((causes, lines * part) for causes, lines in histogram if lines * part > 0)


def merged(*histograms: Histogram) -> Histogram:
    """The lines of `histograms` together, each cause tuple once, in the order first seen."""
    lines: dict[tuple[str, ...], float] = {}
    for histogram in histograms:
        for causes, part in histogram:
            lines[causes] = lines.get(causes, 0.0) + part
    return tuple(lines.items())


def itemized(items: Iterable[tuple[str, ...]]) -> Histogram:
    """The lines of a check that fills by its own items (scripts, files, manifests), each the causes of one item: every
    item weighs the same (#933, #939)."""
    causes = list(items)
    return merged(*(((each, 1 / len(causes)),) for each in causes))


def lost(histogram: Histogram, kept: float) -> Histogram:
    """`histogram` keeping `kept` of its lines, each with its causes; the rest absent (a breach, uncompiled code)."""
    return merged(scaled(histogram, kept), scaled(((("absent",), 1.0),), 1.0 - kept))


def adding(histogram: Histogram, cause: str) -> Histogram:
    """`histogram` with `cause` first among each line's causes (losses book a line under its first), but those
    absent (no tool reaches them to hold them)."""
    return merged(
        *(
            (((causes if "absent" in causes else tuple(dict.fromkeys((cause, *causes)))), lines),)
            for causes, lines in histogram
        )
    )


def filled(histogram: Histogram) -> float:
    """How much of its slot a histogram fills, before tool strength: the mean worth of its lines."""
    return sum(lines * worth(causes) for causes, lines in histogram)


class Detail(str):
    """A result's detail text, with the project file and line it is about when the writer knows them (upstream #550).

    It behaves as plain text everywhere (compare, hash, join, print), so equal texts are one detail and the first
    one's place stays. Derived text is plain again unless made by `reworded`. JSON, HTML and Markdown read `file`
    and `line`.
    """

    __slots__ = ("file", "line")
    file: str | None
    line: int | None

    def __new__(cls, text: str, *, file: str | None = None, line: int | None = None) -> Detail:
        made = super().__new__(cls, text)
        made.file = file or None
        made.line = line if made.file else None
        return made

    @classmethod
    def at(cls, text: str, origin: Origin) -> Detail:
        """`text`, about `origin`'s file and line when that is a project file (not remote, not the whole project)."""
        if origin.path in ("", ".") or is_remote(origin.path):
            return cls(text)
        return cls(text, file=origin.path, line=origin.span.line if origin.span else None)

    @classmethod
    def whole(cls, path: str) -> Detail:
        """A file of the project named alone (`LICENSE`), about the whole file."""
        return cls(path, file=path)

    @classmethod
    def about(cls, text: str, paths: Collection[str]) -> Detail:
        """`text`, about the file in `paths` when there is exactly one."""
        return cls(text, file=next(iter(paths)) if len(paths) == 1 else None)

    @classmethod
    def of(cls, text: str) -> Detail:
        """`text` as a detail: itself when it is one, else with no file or line."""
        return text if isinstance(text, Detail) else cls(text)

    @property
    def where(self) -> str:
        """`src/a.c:3`, `src/a.c`, or "" when it is about no file."""
        return f"{self.file}:{self.line}" if self.line else self.file or ""

    def as_dict(self) -> dict[str, object]:
        return {"text": str(self), "file": self.file, "line": self.line}


def reworded(text: str, detail: str) -> str:
    """`text`, keeping the file and line of the `detail` it was written from."""
    return Detail(text, file=detail.file, line=detail.line) if isinstance(detail, Detail) else text


@dataclass(frozen=True, slots=True, kw_only=True)
class Result:
    status: Status
    message: str
    details: tuple[str, ...] = ()
    # The per-ecosystem, per-unit results this one folds; not compared or printed.
    places: tuple[Placed, ...] = field(default=(), compare=False)
    # The part of the gate's scope it covers, when tools reach only some code (upstream #333); scales its score.
    share: float = 1.0
    # For an UNKNOWN, what the known facts alone fill: unread files may hide a run, but the runs read still count, so
    # deleting what could not be read never raises the score (upstream #478). For a FAIL, the share its runs reach; for
    # a WARN, the share of its code that is in place, gated before merge (see `histogram_of`).
    floor: float = 0.0
    # The rows of `CAUSES` its lines short of passing land on (#931): a WARN names at least one and its status is
    # theirs; a FAIL that names none is absent. An UNKNOWN keeps the causes of what it lifts or lowers.
    causes: tuple[str, ...] = ()
    # Its lines by cause, when the check knows them file by file (#937): they replace `share` and `floor`.
    lines: Histogram = field(default=(), compare=False)
    # What it observes that changes no status and no score: shown in the report's Notes, not among the details (#686).
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.lines:
            self._check_lines()
        if self.status is Status.WARN and not self.causes:
            raise ValueError(f"a WARN names its causes (policy/causes.toml): {self.message!r}")
        if self.status in (Status.WARN, Status.FAIL) and self.causes and status_of(self.causes) is not self.status:
            raise ValueError(f"{self.status} for causes {self.causes} ({status_of(self.causes)}): {self.message!r}")

    def _check_lines(self) -> None:
        """Lines replace the share and floor, add up to all of them, and give the status."""
        if (self.share, self.floor) != (1.0, 0.0):
            raise ValueError(f"lines replace the share and floor: {self.message!r}")
        if not math.isclose(total := sum(part for _, part in self.lines), 1.0):
            raise ValueError(f"lines add up to {total:g}: {self.message!r}")
        # A FAIL needs a failing line, absent ones included; any other status is the worst of the lines a run reaches
        # (a WARN that reaches part of its code keeps its absent lines, as `histogram_of` gives them).
        reached = [status_of(causes) for causes, _ in self.lines if "absent" not in causes]
        worst = max((*reached, *((Status.FAIL,) if len(reached) < len(self.lines) else ())), key=_SEVERITY.index)
        given = worst if self.status is Status.FAIL else max(reached, key=_SEVERITY.index, default=Status.PASS)
        if given is not self.status:
            raise ValueError(f"{self.status} for lines of {given}: {self.message!r}")

    @property
    def histogram(self) -> Histogram:
        """Its lines by cause: `lines`, or as its status, share and floor give them (see `histogram_of`)."""
        return self.lines or histogram_of(self.status, self.share, self.floor, self.causes)

    @property
    def fill(self) -> float:
        """How much of its slot it fills, before tool strength."""
        return filled(self.histogram)

    @property
    def reached(self) -> float:
        """The share of its lines a gate's runs reach: those not absent."""
        return sum(part for causes, part in self.histogram if "absent" not in causes)

    @classmethod
    def passed(cls, message: str, *details: str) -> Result:
        return cls(status=Status.PASS, message=message, details=details)

    @classmethod
    def warned(cls, message: str, *details: str, cause: str) -> Result:
        """A warning, on the row of `CAUSES` that holds it below the bar."""
        return cls(status=Status.WARN, message=message, details=details, causes=(cause,))

    @classmethod
    def failed(cls, message: str, *details: str, cause: str = "") -> Result:
        """A failure: absent, unless `cause` names the row of `CAUSES` that fails it (report-only, by-hand, ...)."""
        return cls(status=Status.FAIL, message=message, details=details, causes=(cause,) if cause else ())

    @classmethod
    def skipped(cls, message: str, *details: str) -> Result:
        """The check does not apply here: not a finding."""
        return cls(status=Status.SKIP, message=message, details=details)

    def with_details(self, *details: str) -> Result:
        return replace(self, details=self.details + details)

    def noted(self, *notes: str) -> Result:
        """The result with `notes` among its notes, once each."""
        return replace(self, notes=tuple(dict.fromkeys((*self.notes, *notes))))


def relined(result: Result, lines: Histogram, *, status: Status, message: str, causes: tuple[str, ...]) -> Result:
    """`result` judged by `lines` (#937), which replace its share and floor."""
    return replace(result, status=status, message=message, causes=causes, lines=lines, share=1.0, floor=0.0)


@dataclass(frozen=True, slots=True, kw_only=True)
class Placed:
    """One ecosystem's result in one unit ("." root, "" whole project), with the tools that ran there."""

    ecosystem: str  # the label; "" until by_ecosystem names it
    unit: str
    result: Result
    tools: tuple[str, ...] = ()
    # The `--auxiliary` names (role, language, directory) matching the code, when it is auxiliary code only.
    auxiliary: tuple[str, ...] = ()
    # The share of its ecosystem's product lines in the unit that it judges: a unit places its product and its
    # auxiliary languages apart (#934).
    part: float = 1.0


DEFAULT_MAX_FILE_SIZE: int = policy_tables.load("limits")["files"]["most_bytes"]


@dataclass(frozen=True, slots=True, kw_only=True)
class Options:
    # Committed files larger than this, in bytes, belong in Git LFS or DVC.
    max_file_size: int = DEFAULT_MAX_FILE_SIZE
    # Actions published by GitHub (actions/, github/) may be pinned to tags.
    allow_official_tags: bool = False
    # Judge by what could be read when some configuration could not, instead of erroring.
    allow_unknown: bool = False
    # The script read as the pipeline of a project without CI (upstream #384).
    local_checks: str | None = None
    # Fetch the other repositories' workflows and actions CI names that the cache lacks, or whose ref can move
    # (see `remote`); without it the validator never uses the network.
    fetch: bool = False


_SKIPPED_DIRECTORIES = frozenset({"node_modules", "__pycache__"})


def _exists(path: Path) -> bool:
    """Whether a listed `path` can be read: not a dangling symlink."""
    return not path.is_symlink() or path.exists()


def _directories(relative: str) -> Iterator[str]:
    """The directories containing a path, as git lists ignored ones: `a/`, then `a/b/`."""
    parts = PurePosixPath(relative).parts[:-1]
    return ("/".join(parts[: index + 1]) + "/" for index in range(len(parts)))


def _is_cmake_file(name: str) -> bool:
    return name == "CMakeLists.txt" or name.endswith(".cmake")


@dataclass(frozen=True, slots=True)
class Project:
    """Read-only view of the source tree being validated; paths are POSIX and relative to `root`."""

    root: Path
    excluded: frozenset[PurePosixPath] = frozenset()
    # `--auxiliary`: code that is not the product's (see `project_validator.facts.auxiliary`).
    auxiliary: tuple[str, ...] = ()
    # `--primary`: the product's code; the rest is auxiliary (upstream #386).
    primary: tuple[str, ...] = ()
    # The repository file's entries; test data and vendored code are left out like `excluded`.
    named: Named = field(default_factory=Named)
    # Cached listings, so the tree is walked once.
    _listed: dict[object, Collection[str]] = field(default_factory=dict, repr=False, compare=False)

    def exists(self, relative: str) -> bool:
        """Whether the file exists with exactly this case (`makefile` is not `Makefile`, even on Windows and macOS)."""
        path = self.root / relative
        return path.is_file() and path.name in self._entries(path.parent) and not self._git_ignores(relative)

    def _entries(self, directory: Path) -> frozenset[str]:
        """The names in `directory`, listed once."""
        key = ("entries", str(directory))
        if key not in self._listed:
            self._listed[key] = frozenset(os.listdir(directory))
        return frozenset(self._listed[key])

    def read_text(self, relative: str) -> str:
        return (self.root / relative).read_text(encoding="utf-8", errors="replace")

    def read_bytes(self, relative: str) -> bytes:
        return (self.root / relative).read_bytes()

    def read_head(self, relative: str, size: int = 4096) -> str:
        """The first `size` bytes of a file as text, for cheap content probes."""
        with (self.root / relative).open("rb") as file:
            return file.read(size).decode("utf-8", errors="replace")

    def files_in(self, relative_directory: str, suffixes: tuple[str, ...]) -> list[str]:
        directory = self.root / relative_directory
        if not directory.is_dir():
            return []
        found = (
            str(PurePosixPath(relative_directory, entry.name))
            for entry in directory.iterdir()
            if entry.is_file() and entry.name.endswith(suffixes)
        )
        return sorted(path for path in found if not self._git_ignores(path))

    def size(self, relative: str) -> int:
        return (self.root / relative).stat().st_size

    def files(self, *, hidden: frozenset[str] = frozenset()) -> list[str]:
        """Every file of the project, skipping hidden, excluded and vendored directories and build trees.

        `hidden` names hidden top-level directories to include (`.github`), or with `**/name` at any depth
        (`**/.vitepress`); `*` includes every hidden directory but those named `!name`.
        """
        if ("files", hidden) not in self._listed:
            self._listed[("files", hidden)] = sorted(self._walk_files(hidden))
        return list(self._listed[("files", hidden)])

    def vendored_files(self, *, hidden: frozenset[str] = frozenset()) -> list[str]:
        """The files below the repository file's vendored entries: left out of `files`, read only as vendored code
        (its sources, its licence files)."""
        named = tuple(self.named.vendored)
        if not named:
            return []
        if ("vendored files", hidden) not in self._listed:  # pragma: no mutate (a cache key)
            walked = self._walk_files(hidden, keep=frozenset(named))
            below = (path for path in walked if any(path == name or path.startswith(f"{name}/") for name in named))
            self._listed[("vendored files", hidden)] = sorted(below)
        return list(self._listed[("vendored files", hidden)])

    def tracked_files(self) -> list[str]:
        """The files git tracks, or every file outside a git checkout; exclusions apply."""
        if "tracked" not in self._listed:
            self._listed["tracked"] = self._git_tracked_files()
        return list(self._listed["tracked"])

    def _git_tracked_files(self) -> list[str]:
        git = shutil.which("git")
        if git is None:
            return self._every_file()
        listed = subprocess.run(  # noqa: S603 - argv list, no shell
            [git, "-C", str(self.root), "ls-files", "-z"], capture_output=True, check=False
        )
        if listed.returncode != 0:
            return self._every_file()
        paths = listed.stdout.decode("utf-8", errors="replace").split("\0")
        if not any(paths) and self._ignored(git):
            return self._every_file()
        return sorted(path for path in paths if path and not self._excludes(path) and (self.root / path).is_file())

    def origin_url(self) -> str | None:
        """The `origin` remote URL, or None (also for a subdirectory of a checkout)."""
        if "origin" not in self._listed:
            url = self._checkout_git("config", "--get", "remote.origin.url") or ""
            self._listed["origin"] = (url,) if url else ()
        return next(iter(self._listed["origin"]), None)

    def shallow(self) -> bool:
        """Whether the history is partial (a shallow clone); true outside a checkout."""
        if "shallow" not in self._listed:
            self._listed["shallow"] = (self._checkout_git("rev-parse", "--is-shallow-repository") or "true",)
        return "false" not in self._listed["shallow"]

    def git(self, *arguments: str) -> str | None:
        """git's output when the project is a checkout root; None otherwise or when git fails."""
        return self._checkout_git(*arguments)

    def last_changed(self, relative: str) -> int | None:
        """Epoch seconds of the last commit changing the file; None without history (no checkout root, shallow
        clone, untracked file)."""
        if self.shallow():
            return None
        found = self._checkout_git("log", "-1", "--format=%ct", "--", relative)
        return int(found) if found and found.isdigit() else None

    def modified(self, relative: str) -> int:
        """The file's mtime, in epoch seconds."""
        return int((self.root / relative).stat().st_mtime)

    def _checkout_git(self, *arguments: str) -> str | None:
        """git's stripped output when the project is a checkout root; None otherwise or when git fails."""
        git = shutil.which("git")
        if git is None or not (self.root / ".git").exists():
            return None
        found = subprocess.run(  # noqa: S603 - argv list, no shell
            [git, "-C", str(self.root), *arguments], capture_output=True, check=False
        )
        return found.stdout.decode("utf-8", errors="replace").strip() if found.returncode == 0 else None

    def ignored(self) -> tuple[str, ...]:
        """The ignored, untracked paths left out of the project (directories end in `/`), sorted."""
        return tuple(sorted(self._ignored_paths()))

    def _git_ignores(self, relative: str) -> bool:
        """Whether git ignores and does not track the file: then it is not the project's (generated code, an SDK)."""
        ignored = self._ignored_paths()
        return bool(ignored) and any(path in ignored for path in (relative, *_directories(relative)))

    def _ignored_paths(self) -> frozenset[str]:
        """The ignored, untracked files and directories (`generated/`)."""
        if "ignored" not in self._listed:
            self._listed["ignored"] = frozenset(self._git_ignored())
        return frozenset(self._listed["ignored"])  # frozenset() of a frozenset copies nothing

    def _git_ignored(self) -> list[str]:
        """What git lists as ignored and untracked; nothing outside a checkout or when it ignores the project itself."""
        git = shutil.which("git")
        if git is None or self._ignored(git):
            return []
        arguments = ("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
        listed = subprocess.run(  # noqa: S603 - argv list, no shell
            [git, "-C", str(self.root), *arguments], capture_output=True, check=False
        )
        if listed.returncode != 0:
            return []
        return [path for path in listed.stdout.decode("utf-8", errors="replace").split("\0") if path]

    def _ignored(self, git: str) -> bool:
        """Whether the enclosing checkout ignores the project directory (mutmut's mutants/): then every file counts as
        tracked."""
        root = self.root.resolve()
        ignored = subprocess.run(  # noqa: S603 - argv list, no shell
            [git, "-C", str(root.parent), "check-ignore", "-q", root.name], capture_output=True, check=False
        )
        return ignored.returncode == 0

    def _left_out(self) -> frozenset[str]:
        """`excluded` and the repository file's test data and vendored code: never judged."""
        if "left out" not in self._listed:
            named = (*self.named.test_data, *self.named.vendored)
            self._listed["left out"] = frozenset({*map(str, self.excluded), *named})
        return frozenset(self._listed["left out"])

    def _excludes(self, relative: str) -> bool:
        path = PurePosixPath(relative)
        return any(str(found) in self._left_out() for found in (path, *path.parents))

    def cmake_files(self) -> list[str]:
        return [path for path in self.files() if _is_cmake_file(PurePosixPath(path).name)]

    def _every_file(self) -> list[str]:
        """Every file outside a git checkout, build trees included (unlike `files`)."""
        return sorted(self._walk_files(frozenset(), build_trees=True))

    def _walk_files(
        self, hidden: frozenset[str], *, build_trees: bool = False, keep: frozenset[str] = frozenset()
    ) -> Iterator[str]:
        """The files `files` lists; `keep` names left-out entries walked all the same."""
        from project_validator.ecosystems import is_build_tree

        left_out = self._left_out() - keep
        for directory, subdirectories, files in os.walk(self.root):
            current = Path(directory)
            relative = PurePosixPath(current.relative_to(self.root).as_posix())
            subdirectories[:] = [
                name
                for name in subdirectories
                if _shown(name, top=current == self.root, hidden=hidden)
                and name not in _SKIPPED_DIRECTORIES
                and str(relative / name) not in left_out
                and (build_trees or not is_build_tree(current / name))
                and not self._git_ignores(f"{relative / name}/")
            ]
            # Dangling symlinks are not project files.
            found = (
                str(PurePosixPath(relative, name))
                for name in files
                if _exists(current / name) and str(relative / name) not in left_out
            )
            yield from (path for path in found if not self._git_ignores(path))


def _shown(name: str, *, top: bool, hidden: frozenset[str]) -> bool:
    """Whether a directory is walked: not hidden, or named in `hidden` (see `Project.files`)."""
    every = "*" in hidden and f"!{name}" not in hidden
    return not name.startswith(".") or every or (top and name in hidden) or f"**/{name}" in hidden


class ExtractionError(Exception):
    """An extractor (`stage`) raised `error`, so nothing can be judged; the fault is the validator's, not the
    project's."""

    def __init__(self, stage: str, error: Exception) -> None:
        super().__init__(f"the facts could not be extracted: {stage} raised {type(error).__name__}: {error}")
        self.stage = stage
        self.error = error


@dataclass(frozen=True, slots=True, kw_only=True)
class Progress:
    """A progress event: an extraction stage or a check starting or done.

    A finished stage carries its time and facts `found`; a check is `index` of `total`.
    """

    kind: Literal["stage", "check"]
    name: str
    done: bool
    seconds: float = 0.0
    found: int = 0
    index: int = 0
    total: int = 0


type Observer = Callable[[Progress], None]


class Context:
    """Everything a check may inspect; CI discovery is computed once and shared between checks."""

    def __init__(self, project: Project, providers: tuple[CiProvider, ...], options: Options) -> None:
        self.project = project
        self.providers = providers
        self.options = options
        self._shared: dict[str, object] = {}
        self._extracted: Facts | ExtractionError | None = None
        self._observers: list[Observer] = []

    def observe(self, observer: Observer) -> None:
        """Send future `Progress` events to `observer`."""
        self._observers.append(observer)

    def notify(self, event: Progress) -> None:
        for observer in self._observers:
            observer(event)

    def shared[T](self, key: str, compute: Callable[[], T]) -> T:
        """`compute()`, cached by `key`, so extractors reading the same files share the work."""
        if key not in self._shared:
            self._shared[key] = compute()
        return cast(T, self._shared[key])

    @cached_property
    def ci_files(self) -> tuple[CiFile, ...]:
        from project_validator.ci import find_ci_files
        from project_validator.ci.local_checks import local_check_files

        # Without CI, a local check script is the pipeline (upstream #384).
        return find_ci_files(self.project, self.providers) or local_check_files(self.project, self.options.local_checks)

    @cached_property
    def local_pipeline(self) -> bool:
        """Whether the pipeline is local checks (no CI), which run by hand."""
        from project_validator.ci.local_checks import LOCAL_CHECKS

        return bool(self.ci_files) and all(ci_file.provider is LOCAL_CHECKS for ci_file in self.ci_files)

    @cached_property
    def ci_currency(self) -> CiCurrency:
        """Which CI configurations are defunct (see `project_validator.ci.defunct`)."""
        from project_validator.ci.defunct import ci_currency
        from project_validator.evidence import README, documents

        # Status badges come from the first README found (root, then .github/, docs/).
        return ci_currency(self.project, self.ci_files, documents(self, README)[:1])

    @cached_property
    def live_ci_files(self) -> tuple[CiFile, ...]:
        """CI files minus defunct providers'; defunct ones count against the project once, in `ci-current`."""
        left_out = {path for defunct in self.ci_currency.defunct for path in defunct.paths}
        return tuple(ci_file for ci_file in self.ci_files if ci_file.path not in left_out)

    @cached_property
    def ci_analysis(self) -> CiAnalysis:
        """The CI jobs the facts show, as the checks judge them."""
        from project_validator.ci import ci_analysis

        return ci_analysis(self.facts)

    @property
    def facts(self) -> Facts:
        """The fact database, built once by `project_validator.extraction`; a failure is kept and re-raised."""
        if self._extracted is None:
            self._extracted = self._extract()
        if isinstance(self._extracted, ExtractionError):
            raise self._extracted
        return self._extracted

    def _extract(self) -> Facts | ExtractionError:
        from project_validator.containment import contain
        from project_validator.extraction import extract_facts

        try:
            return contain(extract_facts(self))
        except ExtractionError as error:
            return error
        except Exception as error:  # noqa: BLE001 - any failure of an extractor is kept, to be reported once
            return ExtractionError("an extractor", error)

    @property
    def extraction_error(self) -> ExtractionError | None:
        """The extraction failure, or None (not tried yet, or succeeded)."""
        return self._extracted if isinstance(self._extracted, ExtractionError) else None

    @cached_property
    def known_only(self) -> Context | None:
        """The project without unknowns that may hide jobs or commands, for `Result.floor`; None if there are none.

        Unknowns that may hide settings stay: an unread setting may turn a tool off.
        """
        from project_validator.facts import Facts, Unknown

        if self.extraction_error is not None:
            return None
        facts = tuple(self.facts)
        kept = tuple(fact for fact in facts if not (isinstance(fact, Unknown) and fact.hides in ("jobs", "commands")))
        if len(kept) == len(facts):
            return None
        known = Context(self.project, self.providers, self.options)
        known._extracted = Facts(kept)
        return known

    @cached_property
    def structure(self) -> ProjectStructure:
        from project_validator.project_map import map_project

        return map_project(self.facts, self.live_ci_files, self.ci_analysis, self.ci_currency.configurations)

    @cached_property
    def tracked_files(self) -> tuple[str, ...]:
        """See `Project.tracked_files`."""
        return tuple(self.project.tracked_files())

    def committed(self, relative: str) -> bool:
        return relative in self.tracked_files


type CheckFunction = Callable[[Context], Result]


def _no_languages() -> frozenset[str]:
    return frozenset()


@dataclass(frozen=True, slots=True, kw_only=True)
class Check:
    name: str
    description: str
    run: CheckFunction = field(repr=False)
    # Former names, still accepted by --only and --skip.
    aliases: tuple[str, ...] = ()
    # The languages the check judges, computed lazily (plugins add components); empty for every project.
    languages_from: Callable[[], frozenset[str]] = field(default=_no_languages, repr=False, compare=False)
    # The tool aspect judged (coverage, format), as the support matrix names it; None without tools.
    aspect: str | None = None

    @property
    def languages(self) -> frozenset[str]:
        """The languages judged, as now known; empty for every project."""
        return self.languages_from()

    def applies_to(self, languages: frozenset[str]) -> bool:
        """Whether the check is language agnostic or shares a language with the project."""
        return not self.languages or bool(self.languages & languages)


def check(*, name: str, description: str, languages: frozenset[str] = frozenset()) -> Callable[[CheckFunction], Check]:
    """Turn a function taking a `Context` and returning a `Result` into a discoverable `Check`."""

    def wrap(function: CheckFunction) -> Check:
        return Check(name=name, description=description, run=function, languages_from=lambda: languages)

    return wrap


def repository_check(*, name: str, description: str) -> Callable[[CheckFunction], Check]:
    """A check of the repository as one (its files or its CI configuration), not of the tools each unit runs: those
    are `answered_check`s. tests/test_architecture.py holds every built-in check to one of the two."""
    return check(name=name, description=description)
