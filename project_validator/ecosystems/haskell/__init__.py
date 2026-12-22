"""Haskell: built with Cabal, Stack or hpack, judged by the GHC versions CI runs.

Modules: `cabal` parses Cabal files, `options` reads GHC options, `practices` judges warnings, `tools` holds the
tools and build outputs.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from project_validator import yaml_support
from project_validator.build_systems.model import standalone_package
from project_validator.ecosystems.haskell.cabal import CabalSyntaxError, parse, top_level
from project_validator.ecosystems.haskell.options import HASKELL_LANGUAGE
from project_validator.ecosystems.model import BuildSystem, Ecosystem, subcommands, toolchain_patterns
from project_validator.facts.axes import versions_axis
from project_validator.facts.paths import directory_of, joined


def _project_packages(text: str) -> tuple[str, ...]:
    """The package directories in a `cabal.project`'s `packages:`, as globs relative to it."""
    try:
        listed = top_level(parse(text), "packages") or ""
    except CabalSyntaxError:
        return ()
    found = []
    for written in re.split(r"[\s,]+", listed):
        entry = joined(None, written)
        if entry.endswith(".cabal"):
            entry = directory_of(entry)
        if entry not in ("", ".") and "://" not in written:
            found.append(entry)
    return tuple(dict.fromkeys(found))


def _stack_packages(text: str) -> tuple[str, ...]:
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError:
        return ()
    # `_members` passes only text with a top-level `packages:`: a mapping.
    listed = document.get("packages") if isinstance(document, Mapping) else None  # pragma: no mutate
    entries = (joined(None, str(entry)) for entry in listed) if isinstance(listed, list) else ()
    return tuple(entry for entry in entries if entry not in ("", "."))


def _members(text: str) -> tuple[str, ...]:
    """The packages a `cabal.project` or `stack.yaml` declares; a package description declares none."""
    if re.search(r"^packages\s*:", text, re.MULTILINE | re.IGNORECASE) and not text.lstrip().startswith("{"):
        return _stack_packages(text) if re.search(r"^\s*-\s", text, re.MULTILINE) else _project_packages(text)
    return ()


def _is_build_tree(directory: Path) -> bool:
    return directory.name in ("dist-newstyle", ".stack-work") or (directory / "cache" / "plan.json").is_file()


def _hpack_languages(text: str) -> frozenset[str]:
    """Haskell if a `package.yaml` has hpack's keys (pnpm also reads `package.yaml`)."""
    return (
        HASKELL_LANGUAGE if re.search(r"^\s*(?:source-dirs|ghc-options|main)\s*:", text, re.MULTILINE) else frozenset()
    )


CABAL = BuildSystem(
    name="Cabal",
    files=("*.cabal", "cabal.project"),
    languages=HASKELL_LANGUAGE,
    is_build_tree=_is_build_tree,
    members=_members,
    standalone=standalone_package,
)
STACK = BuildSystem(name="Stack", files=("stack.yaml",), languages=HASKELL_LANGUAGE, members=_members)
HPACK = BuildSystem(
    name="hpack", files=("package.yaml",), declared_languages=lambda _path, text: _hpack_languages(text)
)

_GHC_VERSION = r"(\d+\.\d+(?:\.\d+)*|latest|recommended|head)"
GHC_VERSIONS = versions_axis("GHC version", "GHC", HASKELL_LANGUAGE)

_CABAL_VERBS = ("build", "test", "run", "install")

HASKELL = Ecosystem(
    label="Haskell",
    links={"Haskell": "https://www.haskell.org/"},
    languages=HASKELL_LANGUAGE,
    build_systems=(CABAL, STACK, HPACK),
    source_suffixes={".hs": "Haskell", ".lhs": "Haskell", ".hs-boot": "Haskell", ".hsc": "Haskell"},
    # Alex and Happy grammars generate Haskell; `.y` is yacc's too.
    ambiguous_suffixes={".x": None, ".y": None, ".chs": "Haskell"},
    toolchain=toolchain_patterns(
        "GHC",
        version=_GHC_VERSION,
        inputs=("ghc-version",),  # haskell-actions/setup
        images=("haskell",),
        image_version=r"(\d+(?:\.\d+)*)",
        more=(
            # A matrix (`"ghc": "9.8.2"`), ghcup, haskell-ci (`ghc-9.8.2`).
            rf"[\"']ghc[\"']\s*:\s*[\"']?{_GHC_VERSION}",
            rf"\bghcup\s+install\s+ghc\s+(?:--set\s+)?{_GHC_VERSION}",
            r"\bghc-(\d+\.\d+(?:\.\d+)*)\b",
        ),
        programs=(
            *subcommands("cabal", *_CABAL_VERBS, *(f"v2-{verb}" for verb in _CABAL_VERBS)),
            *subcommands("stack", "build", "test"),
            "ghc",
        ),
        actions=("haskell-actions/setup", "haskell/actions/setup", "haskell-ci"),
        # A Stackage snapshot pins a GHC: it names a toolchain, not a version.
        labelled=((re.compile(r"--resolver[=\s]+((?:lts|nightly)[-\w.]*)"), "Stackage {}"),),
    ),
)
