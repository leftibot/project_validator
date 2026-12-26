"""The model of an ecosystem: how it is recognised and what its CI toolchains are.

Each ecosystem's knowledge lives in its profile module beside this one; judging is in `project_validator.judging`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from project_validator.build_systems.model import C_AND_CXX, C_FAMILY, OBJECTIVE_C, BuildSystem
from project_validator.core import Project
from project_validator.facts import Facts
from project_validator.facts.arguments import starts_with
from project_validator.facts.manifests import nested, read_toml

__all__ = [
    "C_AND_CXX",
    "C_FAMILY",
    "OBJECTIVE_C",
    "VERSION",
    "BuildSystem",
    "Ecosystem",
    "Kind",
    "ToolchainPatterns",
    "ecosystems_for",
    "languages_of",
    "runs",
    "subcommands",
    "toolchain_patterns",
]


def toml_members(*table: str) -> Callable[[str], tuple[str, ...]]:
    """Workspace members listed under `members` in TOML `table` (Cargo's `workspace`, uv's `tool.uv.workspace`).

    None when the file does not parse: units carry no unknown, and the manifest's dependency reader reports the
    file as unknown."""

    def members(text: str) -> tuple[str, ...]:
        value = nested(read_toml(text), *table, "members")
        return tuple(str(member) for member in value) if isinstance(value, list) else ()

    return members


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolchainPatterns:
    """How a CI job names a language toolchain's versions, and how a job that names none shows it uses one.

    - `versions`: patterns whose first group is a version named in the job's text.
    - `programs`: a program plus subcommands, matched per command (`raco cover` is Racket's, `cover` alone Perl's);
      `directories`: programs run from there (`vendor/bin/`); `usage`: text such as a setup action.
    - `labelled`: patterns naming a toolchain by something else, with their label (resolver `lts-22` is
      "Stackage lts-22").
    - `steps`: a setup action's repository and a reader of its inputs that returns the version (or None).
    - `pinned_by`: root files that pin the version when the job names none (`rust-toolchain.toml`), with the
      version's pattern (first group).
    - `chosen_by`: patterns naming the version the code runs on over the one set up (`-Pmockito.test.java=11`).
    """

    language: str
    versions: tuple[re.Pattern[str], ...]
    programs: tuple[tuple[str, ...], ...] = ()
    directories: tuple[str, ...] = ()
    usage: re.Pattern[str] | None = None
    labelled: tuple[tuple[re.Pattern[str], str], ...] = ()
    steps: tuple[tuple[str, Callable[[Mapping[str, str]], str | None]], ...] = ()
    pinned_by: tuple[tuple[str, re.Pattern[str]], ...] = ()
    chosen_by: tuple[re.Pattern[str], ...] = ()

    def used_by(self, texts: Iterable[str], commands: Iterable[tuple[str, ...]]) -> bool:
        """Whether a job with `texts` running `commands` (each a word tuple) uses the toolchain without naming it."""
        return runs(commands, self.programs, self.directories) or (
            self.usage is not None and any(self.usage.search(text) for text in texts)
        )


def runs(
    commands: Iterable[tuple[str, ...]], programs: Iterable[tuple[str, ...]], directories: Iterable[str] = ()
) -> bool:
    """Whether a command runs one of `programs` (name plus subcommands: `("go", "test")`) or one from `directories`."""
    programs, directories = tuple(programs), tuple(directories)
    return any(starts_with(argv, *programs) or _from(argv, directories) for argv in commands)


def subcommands(program: str, *verbs: str) -> tuple[tuple[str, str], ...]:
    """`program` with each of `verbs`: `subcommands("go", "build", "test")` is `go build`, `go test`."""
    return tuple((program, verb) for verb in verbs)


def _from(argv: tuple[str, ...], directories: tuple[str, ...]) -> bool:
    path = "/" + argv[0].replace("\\", "/") if argv else ""
    return any(f"/{directory.strip('/')}/" in path for directory in directories)


VERSION = r"(\d+\.\d+(?:\.\d+)?)"
"""A version as most toolchains are named: `1.22`, `3.13.1`."""


# Suffix of the input the CI layer adds to hold the contents of the file a `*-version-file` input names.
VERSION_FILE_CONTENTS = "@contents"
# The repository's own action definition; the CI layer attaches it to a `uses: ./` step, so a reader can see the
# runtime it names (`runs.using`).
ACTION_FILES = ("action.yml", "action.yaml")
OWN_ACTION = "./"
OWN_ACTION_DEFINITION = f"action{VERSION_FILE_CONTENTS}"


def input_named(name: str) -> Callable[[Mapping[str, str]], str | None]:
    """A reader of a setup action's input `name`, as written (one version, or one per line)."""
    return lambda inputs: inputs.get(name) or None


def setting_pattern(name: str, value: str, between: str = r"[^\w\n]") -> str:
    """A regex for the setting `name` giving `value` on its line (`node-version: 22`, `--node-version=22`). A file's
    name (`.node-version`) is no setting, and what the next line starts with is no value of it (upstream #748)."""
    return rf"(?<![\w.]){re.escape(name)}{between}+{value}"


def toolchain_patterns(
    language: str,
    *,
    version: str = VERSION,
    inputs: Iterable[str] = (),
    images: Iterable[str] = (),
    image_version: str | None = None,
    more: Iterable[str | re.Pattern[str]] = (),
    programs: Iterable[str | tuple[str, ...]] = (),
    directories: Iterable[str] = (),
    actions: Iterable[str] = (),
    setup: Iterable[str] = (),
    labelled: Iterable[tuple[re.Pattern[str], str]] = (),
    steps: Iterable[tuple[str, Callable[[Mapping[str, str]], str | None]]] = (),
    pinned_by: Iterable[tuple[str, re.Pattern[str]]] = (),
) -> ToolchainPatterns:
    """ToolchainPatterns for `language`; `version` (one group) is matched in setup `inputs` and `images` tags."""
    by_input = (setting_pattern(name, version, r"[^\w@/<>\n]") for name in inputs)  # not a ref (`@17d8`) or range
    by_image = (rf"\b{re.escape(image)}:{image_version or version}" for image in images)
    return ToolchainPatterns(
        language=language,
        versions=tuple(re.compile(found) for found in (*by_input, *by_image, *more)),
        programs=tuple((found,) if isinstance(found, str) else found for found in programs),
        directories=tuple(directories),
        usage=_usage(setup, actions),
        labelled=tuple(labelled),
        steps=tuple(steps),
        pinned_by=tuple(pinned_by),
    )


def _usage(setup: Iterable[str], actions: Iterable[str]) -> re.Pattern[str] | None:
    """A pattern for a `setup-<name>` action or one of `actions` (after the owner); None when there are neither."""
    used = (
        *(rf"\bsetup-{re.escape(name)}\b" for name in setup),
        *(rf"(?<![\w-]){re.escape(action)}" for action in actions),
    )
    return re.compile("|".join(used)) if used else None


type Kind = Literal["language", "format"]


# Ecosystems are registry singletons: they compare and hash by identity.
@dataclass(frozen=True, slots=True, kw_only=True, eq=False)
class Ecosystem:
    """An ecosystem and how it is recognised; what it is judged by is found in its profile module.

    `kind` is `language` (programs: toolchains, tests, coverage) or `format` (data such as JSON or a Dockerfile, judged
    on hygiene: parsing, validation, formatting, linting; no toolchain). `languages` names its languages or formats:
    the key every tool, question and policy uses.

    Recognition: its build systems' files, `source_suffixes`, `source_names` (names or patterns such as
    `Dockerfile.*`), and `detect`, a probe that reads the project (`Project.read_head`) for what names cannot show.
    `locate` says where the probe found each file, so the unit holding it gets it rather than the root.
    `ambiguous_suffixes` count only once the ecosystem is recognised otherwise, as they are shared (`.pl`: Perl or
    Prolog) or do not tell its languages apart (`.h`); each maps to a language, or None to add none.

    Ecosystems of one `family` (C and C++; JavaScript and TypeScript) share build files and tools, so sources win: a
    language a build file declares (CMake's default C and C++) counts only where no family source says otherwise, and
    a source matching `tool_configuration` (`eslint.config.js`) is configuration where the family's other languages
    have sources.
    """

    label: str
    languages: frozenset[str]
    kind: Kind = "language"
    build_systems: tuple[BuildSystem, ...] = ()
    source_suffixes: Mapping[str, str] | None = None
    source_names: Mapping[str, str] | None = None
    # Names a `source_names` pattern matches that are not sources (`Dockerfile.dockerignore`).
    not_source_names: tuple[str, ...] = ()
    ambiguous_suffixes: Mapping[str, str | None] | None = None
    detect: Callable[[Project], frozenset[str]] | None = None
    locate: Callable[[Project], Iterable[tuple[str, str]]] | None = None
    toolchain: ToolchainPatterns | None = None
    # How a CI job shows it builds with the ecosystem besides its toolchain: programs it runs (`("dbt", "build")`),
    # and a pattern for its text (a source suffix, a compiler).
    ci_programs: tuple[tuple[str, ...], ...] = ()
    ci_usage: re.Pattern[str] | None = None
    family: str | None = None
    tool_configuration: tuple[str, ...] = ()
    # For an ecosystem that accompanies a product (a documentation site): its configuration paths. Beside another
    # language's sources, its failures become warnings (`project_validator.judging.check_each_ecosystem`).
    companion: re.Pattern[str] | None = None
    # Directories the ecosystem's build generates (Flutter's android/ and ios/): their code belongs to that build, not
    # to other languages (`project_validator.facts.structure`).
    generated_directories: Callable[[Project], frozenset[str]] | None = None
    # Files and folders of code that is the ecosystem's own, not the product's (a documentation site's hooks and
    # extensions): auxiliary, labelled `label` (docs/rules.md section 3, #714).
    own_code: Callable[[Project], frozenset[str]] | None = None
    # The configurations naming that code that do not parse, as (path, why): the code they name stays product, and
    # the report says so (#714).
    own_code_unread: Callable[[Project], Iterable[tuple[str, str]]] | None = None
    # Files that only set up a developer environment (a shell.nix, a flake of dev shells): beside other languages'
    # sources they are neither a build nor sources (`project_validator.facts.structure`).
    environment_files: Callable[[Project], frozenset[str]] | None = None
    # Test units known from their build files rather than directory names (Racket's X-test package); see
    # `project_validator.facts.roles`.
    test_units: Callable[[Project], frozenset[str]] | None = None
    # Units whose build takes all code from elsewhere in the project (Polylith's components/ and bases/): directory ->
    # source directories. Without sources of its own, such a unit has no code to test
    # (`project_validator.facts.structure.CodeElsewhere`).
    code_elsewhere: Callable[[Project], Mapping[str, tuple[str, ...]]] | None = None
    # Test units known from CI commands (a private package CI runs only through its test scripts), each with the
    # units it tests (its dependencies; empty: every unit).
    ci_test_units: Callable[[Project, Facts], Mapping[str, tuple[str, ...]]] | None = None
    # Name -> https URL of the official page or Wikipedia entry for each language or format, and for the ecosystem
    # when its label differs (BEAM, the JVM) (upstream #411).
    links: Mapping[str, str] = field(default_factory=dict)
    # Formats without lines (images, archives): never counted in a language's share of code (`score.sizes`).
    unlined: frozenset[str] = frozenset()
    # The lines of a file's contents that are code, where not all are (a notebook's code cells): the failsafe counts
    # these (docs/rules.md section 3).
    code_lines: Callable[[bytes], int] | None = None
    # Set when any project may commit its files (images, INI files): they say nothing of which build wrote their
    # directory (`project_validator.facts.repository`).
    incidental: bool = False

    def __post_init__(self) -> None:
        if self.kind == "format" and self.toolchain is not None:
            raise ValueError(f"{self.label}: a format has no toolchain")

    def __repr__(self) -> str:
        return f"Ecosystem({self.label})"

    def used_by(self, texts: Iterable[str], commands: Iterable[tuple[str, ...]]) -> bool:
        """Whether a CI job with `texts` (matrix values, evidence) running `commands` uses the ecosystem."""
        texts, commands = tuple(texts), tuple(commands)
        if runs(commands, self.ci_programs) or (self.ci_usage and any(map(self.ci_usage.search, texts))):
            return True
        toolchain = self.toolchain
        if toolchain is None:
            return False
        named = (*toolchain.versions, *(found for found, _ in toolchain.labelled))
        return toolchain.used_by(texts, commands) or any(pattern.search(text) for pattern in named for text in texts)


def languages_of(ecosystems: Iterable[Ecosystem]) -> frozenset[str]:
    return frozenset().union(*(ecosystem.languages for ecosystem in ecosystems))


def ecosystems_for(languages: frozenset[str], supported: Iterable[Ecosystem]) -> tuple[Ecosystem, ...]:
    """The supported ecosystems among `languages`, in the order they are supported."""
    return tuple(ecosystem for ecosystem in supported if ecosystem.languages & languages)
