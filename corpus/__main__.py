"""`python -m corpus record DIR`: fetch every project of the corpus, validate it, and write what the validator says to
`DIR/<owner>--<repo>.json`; a crash, or an ecosystem a project stands for that is not detected, fails the run unless
the manifest names open issues against the project. With `--expected SIGNED`, so does any difference from a project's
signed-off report in SIGNED.
`python -m corpus diff BASE HEAD`: what changed between two recordings, per project and per check. `fetch` fills the
cache and stops.
`python -m corpus review OUT`: the counts from the per-project review reports in OUT (see corpus/review/README.md)."""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

from corpus import (
    MANIFEST,
    CorpusProject,
    by_name,
    cache_directory,
    fetch,
    observed,
    projects,
    review,
    shard,
    shortfalls,
    unexpected,
    unexplained,
)
from emptyproof.words import counted, share


def _shard(text: str) -> tuple[int, int]:
    """`K/N`: shard K of N, counted from 1."""
    part, _, parts = text.partition("/")
    if not (part.isdigit() and parts.isdigit() and 1 <= int(part) <= int(parts)):
        raise argparse.ArgumentTypeError(f"{text!r} is not K/N with 1 <= K <= N")
    return int(part), int(parts)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m corpus", description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST, help="the projects to use (default: projects.toml)")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("record", "validate the projects and write the recording to DIR"), ("fetch", "fetch and stop")):
        command = commands.add_parser(name, help=text)
        if name == "record":
            command.add_argument("directory", type=Path, metavar="DIR")
        command.add_argument("names", nargs="*", help="only these projects (owner/repo); default: every project")
        command.add_argument("--cache", type=Path, default=cache_directory(), help="where the checkouts are kept")
        command.add_argument("--jobs", type=int, default=4, help="projects validated at once (default: 4)")
        command.add_argument(
            "--shard", type=_shard, default=(1, 1), metavar="K/N", help="only shard K of N of the projects (CI's jobs)"
        )
        if name == "record":
            command.add_argument(
                "--expected", type=Path, metavar="SIGNED", help="fail on any difference from a signed-off report here"
            )
    diff = commands.add_parser("diff", help="what changed between two recordings")
    diff.add_argument("base", type=Path, metavar="BASE")
    diff.add_argument("head", type=Path, metavar="HEAD")
    diff.add_argument("--full", action="store_true", help="print each project's unified diff, not just the summary")
    reviewed = commands.add_parser("review", help="the counts from the per-project review reports in OUT")
    reviewed.add_argument("out", type=Path, metavar="OUT")
    return parser


def _record(selected: list[CorpusProject], cache: Path, jobs: int, directory: Path, expected: Path | None) -> int:
    """Validate `selected` (fetched first), write the recordings, and say what fell short; 1 when a shortfall has no
    open issue to account for it, or a recording differs from its signed-off report in `expected`."""
    directory.mkdir(parents=True, exist_ok=True)
    known, fatal, differ = 0, 0, 0
    with ProcessPoolExecutor(max_workers=jobs) as validating:
        for project, seen in validating.map(observed, selected, [cache] * len(selected)):
            project.recording(directory).write_text(seen, encoding="utf-8")
            problems = shortfalls(project, json.loads(seen))
            unaccounted = unexplained(project, problems)
            for problem in problems:
                issues = (
                    "" if problem in unaccounted else " (known: " + ", ".join(f"#{n}" for n in project.issues) + ")"
                )
                print(f"{project.name}: {problem}{issues}", flush=True)
            fatal += len(unaccounted)
            known += len(problems) - len(unaccounted)
            changes = unexpected(project, seen, expected) if expected else []
            if changes:
                differ += 1
                print(f"{project.name}: differs from its signed-off report", *changes, sep="\n", flush=True)
    differs = "differs from its signed-off report" if differ == 1 else "differ from their signed-off reports"
    signed = f"; {differ} {differs}" if expected else ""
    recorded = f"{counted(len(selected), 'project')} recorded in {directory}"
    print(f"{recorded}; {counted(known, 'known shortfall')}, {fatal} unexplained{signed}")
    return 1 if fatal or differ else 0


def _statuses(recording: dict[str, object]) -> dict[str, str]:
    results = recording.get("results")
    return {str(r["check"]): str(r["status"]) for r in results} if isinstance(results, list) else {}


def _changes(base: dict[str, object], head: dict[str, object]) -> list[str]:
    """The checks whose status changed, as `check: BEFORE → AFTER`; a crash appearing or going is a change too."""
    before, after = _statuses(base), _statuses(head)
    changed = [f"{check}: {before.get(check, '—')} → {after.get(check, '—')}" for check in sorted(before | after)]
    changed = [line for line in changed if not line.endswith(f"{line.split(': ')[1].split(' → ')[0]}")]
    if ("extraction_error" in base) != ("extraction_error" in head):
        changed.insert(0, "extraction: " + ("crashes now" if "extraction_error" in head else "no longer crashes"))
    return changed


def _diff(base: Path, head: Path, *, full: bool) -> int:
    """Print what changed between the recordings in `base` and `head`: a summary line per changed project with its
    status changes, a count of status changes per check, and with `full` each project's unified diff."""
    names = sorted({path.name for path in base.glob("*.json")} | {path.name for path in head.glob("*.json")})
    changed_projects, status_changes = 0, Counter[str]()
    for name in names:
        before = (base / name).read_text(encoding="utf-8") if (base / name).is_file() else ""
        after = (head / name).read_text(encoding="utf-8") if (head / name).is_file() else ""
        if before == after:
            continue
        changed_projects += 1
        changes = _changes(json.loads(before or "{}"), json.loads(after or "{}"))
        status_changes.update(change.split(":")[0] for change in changes)
        detail = "; ".join(changes) if changes else "details only (messages, map or unread reasons)"
        print(f"{name.removesuffix('.json').replace('--', '/')}: {detail}")
        if full:
            print("\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), "base", "head", lineterm="")))
    print(
        f"{share(changed_projects, len(names), 'project')} {'differs' if changed_projects == 1 else 'differ'}"
        + (f"; status changes: {dict(status_changes)}" if status_changes else "")
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    if arguments.command == "diff":
        return _diff(arguments.base, arguments.head, full=arguments.full)
    if arguments.command == "review":
        print(review.summary(arguments.out))
        return 0
    listed = projects(arguments.manifest)
    selected = shard(by_name(arguments.names, listed) if arguments.names else listed, *arguments.shard)
    cache: Path = arguments.cache
    with ThreadPoolExecutor(max_workers=8) as fetching:
        list(fetching.map(lambda project: fetch(project, cache), selected))
    if arguments.command == "fetch":
        print(f"{counted(len(selected), 'project')} in {cache}")
        return 0
    return _record(selected, cache, arguments.jobs, arguments.directory, arguments.expected)


if __name__ == "__main__":
    sys.exit(main())
