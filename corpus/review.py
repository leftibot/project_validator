"""Combine the per-project review reports (`OUT/<owner>--<repo>/report.json`, in the format of
corpus/review/REPORT-FORMAT.md) into the counts a review's summary is written from: findings by kind and severity and
by check, the gaming moves measured against what was caught, the levels, the experiments and the verdicts."""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from emptyproof.words import counted, share

Report = dict[str, Any]


def reports(directory: Path) -> dict[str, Report]:
    """Every readable report under `directory`, by project (`owner/repo`); an unreadable one is named on stderr."""
    found: dict[str, Report] = {}
    for path in sorted(directory.glob("*/report.json")):
        try:
            found[path.parent.name.replace("--", "/", 1)] = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            print(f"unreadable: {path}: {error}", file=sys.stderr)
    return found


def _findings(found: dict[str, Report]) -> list[str]:
    kinds: Counter[tuple[str, str]] = Counter()
    by_check: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for name, report in found.items():
        for finding in report.get("findings", []):
            kinds[(finding.get("kind", "?"), finding.get("severity", "?"))] += 1
            for check in finding.get("checks") or ["(none)"]:
                line = f"{name}: [{finding.get('severity')}] {finding.get('title')}"
                by_check[f"{finding.get('kind')} / {check}"].append((name, line))
    lines = ["Findings by kind and severity:"]
    lines += [f"  {kind:16} {severity:7} {count}" for (kind, severity), count in sorted(kinds.items())]
    lines.append("\nBy kind and check, most projects first:")
    for key, items in sorted(by_check.items(), key=lambda item: -len({name for name, _ in item[1]})):
        lines.append(f"\n## {key}: {counted(len({name for name, _ in items}), 'project')}")
        lines += [f"  - {line}" for _, line in items]
    return lines


def _gaming(found: dict[str, Report]) -> list[str]:
    moves = [(name, move) for name, report in found.items() for move in report.get("gaming", [])]
    uncaught = [
        (name, float(move["points"]))
        for name, move in moves
        if move.get("caught") == "no" and isinstance(move.get("points"), int | float)
    ]
    points = [earned for _, earned in uncaught]
    worth = len({name for name, earned in uncaught if earned >= 2})
    lines = ["\nGaming moves:"]
    if points:
        lines.append(
            f"  {counted(len(moves), 'move')} tried, {len(points)} measured and not caught: median"
            f" +{statistics.median(points)}, largest +{max(points)};"
            f" {share(worth, len(found), 'project')} {'has' if worth == 1 else 'have'} one worth 2 points or more"
        )
    lines += [
        f"  {name}: {move.get('points')} pts, caught={move.get('caught')}: {str(move.get('move'))[:160]}"
        for name, move in moves
    ]
    return lines


def _verdicts(found: dict[str, Report]) -> list[str]:
    lines = ["\nExperiments:"]
    for name, report in found.items():
        if experiment := report.get("experiment"):
            lines.append(
                f"  {name}: moved_as_said={experiment.get('moved_as_said')}"
                f" real={experiment.get('real_improvement')} {experiment.get('before')} -> {experiment.get('after')}:"
                f" {str(experiment.get('step'))[:120]}"
            )
    levels = Counter(report.get("score", {}).get("level") for report in found.values())
    lines.append(f"\nLevels: {dict(sorted(levels.items(), key=str))}")
    for section in ("meaningful", "actionable"):
        verdicts = Counter(item.get("verdict") for report in found.values() for item in report.get(section, []))
        lines.append(f"{section.capitalize()}: {dict(verdicts)}")
    order = Counter(report.get("proportionate", {}).get("order_matches") for report in found.values())
    lines.append(f"Order matches a maintainer's: {dict(order)}")
    return lines


def summary(directory: Path) -> str:
    """The counts for the reports under `directory`, as text."""
    found = reports(directory)
    return "\n".join([f"{counted(len(found), 'report')}\n", *_findings(found), *_gaming(found), *_verdicts(found)])
