"""The project reports' commands, as the workflows run them (see project_reports/README.md).

python -m project_reports matrix [--changed DATA]        the names, as JSON, for a job matrix (with --changed, only
                                                     those with something new to score since DATA's results)
python -m project_reports evaluate OUT [NAME...]         fetch and score projects (default: all) into OUT/<slug>.json
python -m project_reports record RESULTS DATA --date D   add a night's results to the data directory
python -m project_reports check --base BASE.toml --out PREVIEW.md
                                                     check the entries a pull request adds, and preview them
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from project_reports import MANIFEST, Entry, ManifestError, by_name, entries, parse, reference_names
from project_reports.evaluation import evaluate, failed, fetch, remote_head, write
from project_reports.history import changed_since, record
from project_reports.rules import Repository, changed, duplicates, github_repository, problems, token
from project_validator.losses import in_points
from project_validator.score import SCORE_VERSION, UNREAD_GATE, where

PREVIEW_MARKER = "<!-- project-reports-preview -->"
PREVIEW_STEPS = 5
DEFAULT_CACHE = Path(tempfile.gettempdir()) / "project_validator-project-reports"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m project_reports", description="Score the projects reported on.")
    parser.add_argument("--manifest", type=Path, default=MANIFEST, help="the project list (default: projects.toml)")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("matrix", help="print the projects' names as JSON")
    listing.add_argument(
        "--changed", type=Path, metavar="DATA", help="only the projects with a new commit since DATA's last results"
    )
    evaluating = commands.add_parser("evaluate", help="fetch and score projects")
    evaluating.add_argument("out", type=Path, help="the directory to write each result to")
    evaluating.add_argument("names", nargs="*", help="the projects (default: every one)")
    evaluating.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="where the checkouts are kept")
    evaluating.add_argument("--validator", default="local", help="the validator's commit, as recorded")
    recording = commands.add_parser("record", help="add a night's results to the data directory")
    recording.add_argument("results", type=Path)
    recording.add_argument("data", type=Path)
    recording.add_argument("--date", default=datetime.now(UTC).date().isoformat())
    checking = commands.add_parser("check", help="check the entries a pull request adds or changes, and preview them")
    checking.add_argument("--base", type=Path, required=True, help="the base branch's projects.toml (may be absent)")
    checking.add_argument("--out", type=Path, required=True, help="where to write the preview (Markdown)")
    checking.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    checking.add_argument("--validator", default="local")
    return parser


def _evaluated(entry: Entry, cache: Path, validator: str) -> dict[str, object]:
    try:
        directory, commit = fetch(entry, cache)
    except RuntimeError as error:
        return failed(entry, str(error), validator=validator)
    return evaluate(entry, directory, commit=commit, validator=validator)


def _named(slot: Mapping[str, str]) -> str:
    """`` `coverage` (Rust) ``: a slot, as the preview names it."""
    place = where(slot["ecosystem"], slot["unit"])
    return f"`{slot['check']}`" + (f" ({place})" if place else "")


def loss_lines(scored: Mapping[str, object]) -> list[str]:
    """Where the score loses its points, by cause, with the slots that cost the most: none for a night recorded before
    the score said."""
    found = scored.get("losses")
    if not isinstance(found, list) or not found:
        return []
    lines = ["Where points are lost:", ""]
    for each in found:
        slots = each["slots"][:PREVIEW_STEPS]
        named = ", ".join(_named(slot) for slot in slots)
        more = f" and {len(each['slots']) - len(slots)} more" if len(each["slots"]) > len(slots) else ""
        lines.append(f"- {each['title']}: {in_points(float(each['points']))} points ({named}{more})")
    return [*lines, ""]


def _preview_lines(entry: Entry, found: list[str], result: dict[str, object] | None) -> list[str]:
    lines = [f"### [{entry.name}]({entry.url}), a {entry.language} project", ""]
    if found:
        return [*lines, "Can not join yet:", "", *(f"- {problem}" for problem in found), ""]
    scored = result.get("score") if result else None
    if not isinstance(scored, dict):
        return [*lines, f"Could not be scored: {result.get('error') if result else 'no result'}", ""]
    lines += [f"**{scored['summary']}**", "", *loss_lines(scored)]
    steps = scored.get("next_steps")
    if isinstance(steps, list) and steps:
        lines += ["Next steps that would raise it most:", ""]
        for step in steps[:PREVIEW_STEPS]:
            place = where(step["ecosystem"], step["unit"]) if step["check"] else step["message"]
            name = f"`{step['check']}`" if step["check"] else UNREAD_GATE
            lines.append(f"- {name}{f' ({place})' if place else ''}: +{float(step['points']):.1f} points")
        lines.append("")
    return lines


def check(
    base: Sequence[Entry],
    head: Sequence[Entry],
    repository: Callable[[str], Repository],
    evaluated: Callable[[Entry], dict[str, object]],
) -> tuple[bool, str]:
    """Whether the entries `head` adds or changes may join, and the preview to comment: each entry's problems, or its
    score and top next steps."""
    lines = [PREVIEW_MARKER, "## Project report preview", ""]
    ok = True
    if twice := duplicates(head):
        ok = False
        lines += [f"Listed more than once: {', '.join(twice)}", ""]
    new = changed(base, head)
    if not new:
        lines += ["No entry is added or changed.", ""]
    seeds, reference = {entry.name for entry in base if entry.seed}, reference_names()
    for entry in new:
        found = problems(entry, repository(entry.name), reference=entry.name in reference)
        if entry.seed and entry.name not in seeds:  # entries others add need the maintainers' consent
            found.insert(0, 'only the seed list may say `consent = "seed"`: link to the maintainers\' approval')
        ok = ok and not found
        lines += _preview_lines(entry, found, None if found else evaluated(entry))
    lines.append(f"Scored by score version {SCORE_VERSION}. 100% is every quality gate that applies in place.")
    return ok, "\n".join(lines) + "\n"


def _matrix(listed: Sequence[Entry], changed: Path | None) -> list[str]:
    """The names to score: every one, or with `changed` (the data directory), those with something new since."""
    if changed is None:
        return [entry.name for entry in listed]
    return changed_since(listed, changed, lambda name: remote_head(by_name([name], listed)[0]))


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        listed = entries(arguments.manifest)
    except ManifestError as error:
        print(f"project_reports: {error}", file=sys.stderr)
        return 1
    if arguments.command == "matrix":
        print(json.dumps(_matrix(listed, arguments.changed)))
    elif arguments.command == "evaluate":
        for entry in by_name(arguments.names, listed) if arguments.names else listed:
            print(write(_evaluated(entry, arguments.cache, arguments.validator), arguments.out))
    elif arguments.command == "record":
        for name in record(arguments.results, arguments.data, arguments.date):
            print(name)
    else:
        base_text = arguments.base.read_text(encoding="utf-8") if arguments.base.is_file() else ""
        ok, preview = check(
            parse(base_text, lenient=True),
            listed,
            lambda name: github_repository(name, token()),
            lambda entry: _evaluated(entry, arguments.cache, arguments.validator),
        )
        arguments.out.parent.mkdir(parents=True, exist_ok=True)
        arguments.out.write_text(preview, encoding="utf-8")
        print(preview)
        return 0 if ok else 1
    return 0


if __name__ == "__main__":  # pragma: no cover - run as a module
    sys.exit(main())
