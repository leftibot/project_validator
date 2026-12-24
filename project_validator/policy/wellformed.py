"""Wellformed policy: every data file (docs' and tooling's too) parses.

Malformed test data and files too large to read are reported, not judged.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace

from project_validator.core import Detail, Histogram, Result, itemized, reworded
from project_validator.policy import files, unknown
from project_validator.questions.wellformed import WellformedAnswer


def _files(count: int, format_: str) -> str:
    return f"{count} {format_} file{'s' * (count != 1)}"


def _them(count: int) -> str:
    """The files spoken of: one is "it" (upstream #752)."""
    return "it" if count == 1 else "them"


def _unread(unread: Mapping[str, str], format_: str) -> Iterator[str]:
    """Why files were not parsed: named when alone, counted when several share a reason."""
    by_reason: dict[str, list[str]] = {}
    for path, why in unread.items():
        by_reason.setdefault(why, []).append(path)
    for why, paths in by_reason.items():
        if len(paths) == 1:
            yield Detail(f"{paths[0]}: not parsed, {why}", file=paths[0])
        else:
            yield f"{_files(len(paths), format_)} not parsed, {why}"


def judge_wellformed(answer: WellformedAnswer, *, allow_unknown: bool) -> Result:
    """Every judged file must parse, which is never unknown, since the files are read here. Whether CI checks them
    is, where what a formatter reaches is not known: an error unless `allow_unknown`."""
    noted = (
        *(reworded(f"test data, not judged: {problem}", problem) for problem in answer.test_problems),
        *_unread(answer.unread, answer.language),
    )
    if answer.problems:
        return _broken(answer, noted)
    if not answer.parsed:
        return _nothing_parsed(answer, noted)
    count = len(answer.parsed)
    parsed = f"{_files(count, answer.language)} parse{'s' * (count == 1)}"
    if answer.language not in _HINTS:  # other formats (images, INI) have no checker asked here
        return Result.passed(parsed, *noted)
    if answer.checked_by:
        return Result.passed(f"{parsed}, and CI checks {_them(count)} with {', '.join(answer.checked_by)}", *noted)
    readers = sorted(set(answer.read_by.values()))
    unchecked = [path for path in answer.parsed if path not in answer.read_by]
    if not unchecked:
        return Result.passed(f"{parsed}, and CI reads {_them(count)} with {', '.join(readers)}", *noted)
    if answer.unknowns and not allow_unknown:
        return unknown(f"whether CI checks {_files(len(unchecked), answer.language)}", answer.unknowns, *noted)
    return _unchecked(answer, unchecked, readers, noted)


def _broken(answer: WellformedAnswer, noted: tuple[str, ...]) -> Result:
    """The failure for files that do not parse."""
    count = len(answer.problems)
    verb = "does" if count == 1 else "do"
    broken = dict.fromkeys(problem.split(":")[0] for problem in answer.problems)
    fix = f"fix {files(broken)} so that {'it parses' if len(broken) == 1 else 'they parse'}"
    # Evidence beats configuration (ground-truth rule, 2026-12-08): a CI check that lets a broken file through
    # is not in effect for it.
    gate = (
        (f"CI seems to check them with {', '.join(answer.checked_by)}, yet this got through: it is not in effect",)
        if answer.checked_by
        else ()
    )
    failed = Result.failed(f"{_files(count, answer.language)} {verb} not parse", *answer.problems, *gate, *noted, fix)
    # Each file its own item: those that parse fill, those that don't are absent (#933, #939).
    return replace(failed, lines=_by_file(answer, broken))


def _nothing_parsed(answer: WellformedAnswer, noted: tuple[str, ...]) -> Result:
    """The pass when no file was parsed: all test data, all unread, or none at all."""
    if answer.test_data:
        return Result.passed(f"{_files(len(answer.test_data), answer.language)} of test data, not judged", *noted)
    if answer.unread:
        return Result.passed(f"{_files(len(answer.unread), answer.language)} not parsed", *noted)
    return Result.passed(f"no {answer.language} file to parse", *noted)


def _unchecked(answer: WellformedAnswer, unchecked: list[str], readers: list[str], noted: tuple[str, ...]) -> Result:
    """The failure for parsed files nothing in CI checks, keeping the checked files' lines."""
    # A parse here is a snapshot, not a gate (docs/rules.md section 1): nothing stops the next commit from breaking a
    # file. A file nothing in CI checks fails, as code no run reaches does; the checked files keep their lines
    # (ground-truth rule, 2026-12-08).
    them = _them(len(unchecked))
    hint = f"check {them} in CI: {_HINTS[answer.language]}"
    more = len(answer.read_by)
    read = f" ({more} more {'is' if more == 1 else 'are'} read by {', '.join(readers)})" if readers else ""
    found = Result.failed(
        f"{_files(len(unchecked), answer.language)} parse{'s' * (len(unchecked) == 1)} today, but nothing in CI "
        f"checks {them}{read}",
        *(Detail(path, file=path) for path in unchecked[:_LISTED]),
        *([f"and {len(unchecked) - _LISTED} more"] if len(unchecked) > _LISTED else []),
        *noted,
        hint,
    )
    return replace(found, lines=_by_file(answer, unchecked))


def _by_file(answer: WellformedAnswer, absent: Iterable[str]) -> Histogram:
    """The parsed files and those `absent`, each its own item (#939): the parsed ones not absent fill."""
    missing = set(absent)
    return itemized(("absent",) if path in missing else () for path in dict.fromkeys((*answer.parsed, *missing)))


_LISTED = 5


# What checks each format's files in CI; a format not here has no checker asked.
_HINTS = {
    "JSON": "the check-json pre-commit hook, check-jsonschema or prettier --check",
    "YAML": "the check-yaml pre-commit hook, yamllint or check-jsonschema",
    "TOML": "the check-toml pre-commit hook or taplo check",
    "XML": "the check-xml pre-commit hook or xmllint --noout",
    "Dockerfile": "hadolint, docker build --check, or build the image",
}


__all__ = ["judge_wellformed"]
