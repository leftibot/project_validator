"""Dependencies: each package manager's manifests and lockfiles, and vendored code (upstream #412)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import PurePosixPath

from project_validator.about.detail import Detail, and_more, in_product
from project_validator.facts import Fact, Facts
from project_validator.facts.dependencies import Declared, Locked
from project_validator.facts.licenses import OtherHolders
from project_validator.facts.roles import VENDOR_DIRECTORIES
from project_validator.facts.structure import SourceFile
from project_validator.named import FILE_NAME
from project_validator.words import counted, folder

# How many paths are named before the rest are counted.
SHOWN = 3


def _named(paths: Iterable[str]) -> str:
    """`Cargo.toml, crates/a/Cargo.toml and 4 more`."""
    paths = list(dict.fromkeys(paths))
    rest = len(paths) - SHOWN
    return ", ".join(paths[:SHOWN]) + and_more(rest)


def _products(facts: Iterable[Fact]) -> list[str]:
    """The paths of the product's facts, not its test fixtures'."""
    return [fact.origin.path for fact in in_product(facts)]


def _vendor_folder(path: str) -> str:
    """The vendor directory holding `path` (`third_party/`), else its own folder (a minified bundle)."""
    parts = PurePosixPath(path).parts
    index = next((at for at, part in enumerate(parts[:-1]) if part.lower() in VENDOR_DIRECTORIES), len(parts) - 2)
    return folder("/".join(parts[: index + 1]) if index >= 0 else ".")


def _vendored(facts: Facts) -> Detail | None:
    paths = [source.path for source in facts.of(SourceFile) if source.vendored]
    if not paths:
        return None
    folders = sorted(set(map(_vendor_folder, paths)))
    return Detail(
        group="Dependencies",
        subject="vendored code",
        text=f"{counted(len(paths), 'file')} in {_named(folders)}",
        data={"files": len(paths), "folders": folders},
    )


def _other_holders(facts: Facts) -> Detail | None:
    """The sources naming only other copyright holders: product, unless named vendored (#721)."""
    found = sorted(facts.of(OtherHolders), key=lambda fact: fact.origin.path)
    if not found:
        return None
    named = _named(f"{fact.origin.path} ({', '.join(fact.holders)})" for fact in found)
    one = len(found) == 1
    return Detail(
        group="Dependencies",
        subject="other copyright holders",
        text=f"{counted(len(found), 'file')} {'names' if one else 'name'} a copyright holder the license does not: "
        f"{named}; if {'it is' if one else 'they are'} another project's code, name {'it' if one else 'them'} "
        f"vendored in {FILE_NAME}",
        data={
            "files": [fact.origin.path for fact in found],
            "holders": {f.origin.path: list(f.holders) for f in found},
        },
    )


def _counts(declared: list[Declared]) -> tuple[str, dict[str, list[str]]]:
    """`12 direct dependencies and 3 for development, ` and the names; nothing unless every manifest was read. A name
    in both counts as direct."""
    if not declared or any(fact.direct is None for fact in declared):
        return "", {}
    direct = sorted({name for fact in declared for name in fact.direct or ()})
    development = sorted({name for fact in declared for name in fact.development} - set(direct))
    words = counted(len(direct), "direct dependency", "direct dependencies")
    if development:
        words += f" and {len(development)} for development"
    return f"{words}, ", {"direct": direct, "development": development}


def dependencies(facts: Facts) -> Iterator[Detail]:
    """Each package manager's manifests and lockfiles, then the vendored code, then code that may be another
    project's."""
    managers = sorted({fact.manager for fact in facts.of(Declared)})
    for manager in managers:
        manifests = list(in_product(facts.where(Declared, manager=manager)))
        declared = [fact.origin.path for fact in manifests]
        if not declared:
            continue
        locked = _products(facts.where(Locked, manager=manager))
        lock = f"locked by {_named(locked)}" if locked else "no lockfile"
        count, names = _counts(manifests)
        yield Detail(
            group="Dependencies",
            subject=manager,
            text=f"{count}declared in {_named(declared)}; {lock}",
            data={"declared": list(dict.fromkeys(declared)), "locked": list(dict.fromkeys(locked)), **names},
        )
    if vendored := _vendored(facts):
        yield vendored
    if others := _other_holders(facts):
        yield others


__all__ = ["dependencies"]
