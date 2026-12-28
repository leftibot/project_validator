"""Recognising operating systems, compilers and language toolchains in CI configuration text."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from project_validator.ecosystems import ToolchainPatterns, registered
from project_validator.facts import ActionStep
from project_validator.facts.jobs import Toolchain
from project_validator.text import matching_names, pattern

if TYPE_CHECKING:
    from project_validator.core import Project

OPERATING_SYSTEMS = (
    pattern("linux", r"\b(ubuntu|linux|debian|fedora|alpine|centos|rocky|archlinux)\b"),
    pattern("windows", r"\b(windows|win32|win64|vs20\d\d)\b|visual studio"),
    pattern("macos", r"\b(macos|osx|mac-os)\b"),
)

COMPILERS = (
    # Not a cross compiler (`arm-linux-gnueabihf-gcc`) nor `gcc-multilib`, which clang jobs install.
    # MSYS2's MINGW64, MINGW32 and UCRT64 environments use gcc (CLANG64 uses clang).
    pattern("gcc", r"(?<![\w-])gcc\b(?!-multilib)|(?<![\w-])g\+\+(?!-multilib)|\bmingw|\bucrt64\b"),
    # setup-cpp calls clang `llvm` (`compiler: llvm-19.1.1`).
    pattern("clang", r"\bclang(?![-_]?(tidy|format|d|-apply-replacements)(?:\b|_))|\bllvm-\d|\bcompiler\W+llvm\b"),
    # Emscripten's emcc is a clang for WebAssembly: its own compiler and platform (#725).
    pattern("emscripten", r"\bemsdk\b|\bemcmake\b|\bemmake\b|\bemcc\b|(?<![\w-])em\+\+"),
    pattern("appleclang", r"\bapple-?clang\b"),
    # MSVC's compiler is `cl` when a build names it (`-DCMAKE_C_COMPILER=cl`, `CC=cl`).
    pattern("msvc", r"\bmsvc|visual studio|\bvs20\d\d\b|\bcl\.exe\b|\bvcvars|(?:_COMPILER|\bCC|\bCXX)(?::\w+)?=cl\b"),
    # fortran-lang/setup-fortran names Intel's compilers `intel` and `intel-classic`.
    pattern("intel", r"\bicp?x\b|\bicp?c\b|intel-oneapi|\bcompiler\W+intel\b"),
)
# The compilers of Fortran alone, by family: a job naming one compiles no C or C++ with it (upstream #777).
FORTRAN_COMPILERS = (
    pattern("gcc", r"\bgfortran\b"),
    pattern("intel", r"\bifx\b|\bifort\b"),
    pattern("flang", r"\b(?:llvm-)?flang(?:-new)?\b"),
)

RUNNER_DEFAULT_COMPILERS = {"linux": "gcc", "macos": "appleclang", "windows": "msvc"}
# The system `cc` of the BSDs vmactions boots (upstream #224).
RUNNER_DEFAULT_COMPILERS |= {"freebsd": "clang", "openbsd": "clang", "netbsd": "gcc", "dragonflybsd": "gcc"}
# Ecosystems whose jobs use the runner's default compiler when they name none.
COMPILING_ECOSYSTEMS = frozenset({"C", "C++", "Fortran"})


# A runner's architecture from its labels (`ubuntu-24.04-arm`, `ARM64`), else from GitHub's hosted images: Linux and
# Windows are x64 unless `-arm`; macOS is Apple silicon from macos-14, Intel up to macos-13 and in `-large` sizes
# (`-xlarge` is Apple silicon). Labels merely containing an image name (`buildjet-4vcpu-ubuntu-2204`) don't say.
_ARCHITECTURES = (
    ("arm64", re.compile(r"\b(?:arm64|aarch64|arm)\b|-xlarge\b")),
    ("x64", re.compile(r"\b(?:x64|x86_64|amd64)\b|(?<!\S)macos-(?:1[0-3]|10\.15)(?:\.\d+)?\b|-large\b")),
    ("arm64", re.compile(r"(?<!\S)macos-")),
    ("x64", re.compile(r"(?<!\S)(?:ubuntu|windows)-")),
)


def runner_architecture(labels: str) -> str:
    """The architecture (`arm64`, `x64`) the space-separated runner `labels` select, or `""` if they don't say."""
    text = labels.lower()
    return next((architecture for architecture, regex in _ARCHITECTURES if regex.search(text)), "")


def detect_operating_systems(text: str) -> list[str]:
    return matching_names((text,), OPERATING_SYSTEMS)


def detect_compilers(text: str) -> list[str]:
    return matching_names((text,), COMPILERS)


def detect_fortran_compilers(text: str) -> list[str]:
    """The Fortran compilers `text` names (see `FORTRAN_COMPILERS`)."""
    return matching_names((text,), FORTRAN_COMPILERS)


DEFAULT_VERSION = "default"


def toolchains() -> dict[str, ToolchainPatterns]:
    """Language -> how a job names its versions, or shows it uses the language without naming one."""
    return {ecosystem.toolchain.language: ecosystem.toolchain for ecosystem in registered() if ecosystem.toolchain}


def _chosen_versions(patterns: ToolchainPatterns, texts: tuple[str, ...]) -> set[str]:
    """The versions the first naming text chooses over the one set up (see `ToolchainPatterns.chosen_by`)."""
    found = ({match[1] for regex in patterns.chosen_by for match in regex.finditer(text)} for text in texts)
    return next((versions for versions in found if versions), set())


def _named_versions(patterns: ToolchainPatterns, text: str) -> set[str]:
    versions = {match[1] for regex in patterns.versions for match in regex.finditer(text)}
    return versions | {label.format(match[1]) for regex, label in patterns.labelled for match in regex.finditer(text)}


def _step_versions(patterns: ToolchainPatterns, steps: Iterable[ActionStep]) -> set[str]:
    """The versions the setup actions' inputs name, one per line (setup-dotnet's `dotnet-version: |` block)."""
    readers = dict(patterns.steps)
    found = (read(step.inputs) for step in steps if (read := readers.get(step.uses.partition("@")[0])) is not None)
    return {
        line.strip() for versions in found if versions is not None for line in versions.splitlines() if line.strip()
    }


def pinned_versions(project: Project) -> dict[str, str]:
    """Language -> the version the project's files pin for a job that names none (`rust-toolchain.toml`'s channel)."""
    pinned: dict[str, str] = {}
    for language, patterns in toolchains().items():
        for name, version in patterns.pinned_by:
            if project.exists(name) and (found := version.search(project.read_text(name))) is not None:
                pinned[language] = found[1]
                break
    return pinned


def _language_toolchains(
    language: str,
    patterns: ToolchainPatterns,
    texts: tuple[str, ...],
    commands: Commands,
    steps: Iterable[ActionStep] = (),
    pinned: str | None = None,
) -> set[Toolchain]:
    """The versions a build option chooses; else those the first naming text and setup actions name; else, if the
    language is only used, the pinned version or the default."""
    if chosen := _chosen_versions(patterns, texts):
        return {Toolchain(language=language, version=version) for version in chosen}
    versions = next((found for text in texts if (found := _named_versions(patterns, text))), set())
    versions |= _step_versions(patterns, steps)
    if not versions and patterns.used_by(texts, commands):
        versions = {pinned or DEFAULT_VERSION}
    return {Toolchain(language=language, version=version) for version in versions}


# The commands a job runs, each as its words.
type Commands = tuple[tuple[str, ...], ...]


def detect_ecosystems(texts: Iterable[str], commands: Commands) -> frozenset[str]:
    """The registered ecosystems a CI job uses, from its `texts` (matrix values, evidence) and `commands`."""
    texts = tuple(texts)
    return frozenset(ecosystem.label for ecosystem in registered() if ecosystem.used_by(texts, commands))


def detect_toolchains(
    texts: Iterable[str], commands: Commands, steps: Iterable[ActionStep] = (), pinned: Mapping[str, str] | None = None
) -> frozenset[Toolchain]:
    """The toolchains a CI job names or uses; one used without a version gets `pinned`'s (see `pinned_versions`)."""
    texts, steps, pinned = tuple(texts), tuple(steps), pinned or {}
    return frozenset(
        toolchain
        for language, patterns in toolchains().items()
        for toolchain in _language_toolchains(language, patterns, texts, commands, steps, pinned.get(language))
    )
