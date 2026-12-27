"""Command line interface: `python3 -m project_validator [options] [path]`."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path, PurePosixPath

from project_validator import __version__, gitignore, yaml_support
from project_validator.addresses import check_id, place_id
from project_validator.analysis import Analysis, analyse
from project_validator.comparison import Comparison, ComparisonError, check_version, compare, earlier
from project_validator.core import (
    DEFAULT_MAX_FILE_SIZE,
    Check,
    Context,
    Detail,
    ExtractionError,
    Observer,
    Options,
    Project,
)
from project_validator.ecosystems import applies_to
from project_validator.explanations import explain
from project_validator.facts.auxiliary import COMMAND_LINE_KEY, Selectors
from project_validator.grid import render_grid, where_from
from project_validator.named import FILE_NAME, read_named
from project_validator.plugins import PluginError, discover
from project_validator.questions.answers import answers
from project_validator.runner import Report, SelectionError, product_only, select, succeeded
from project_validator.score import Score, shortfalls
from project_validator.support_matrix import as_dict, render, support_matrix
from project_validator.views import console as console_view
from project_validator.views import html as html_view
from project_validator.views import text as text_view
from project_validator.views import tui as tui_view
from project_validator.views.progress import ProgressView

EXIT_SUCCESS = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_FLOOR = 3  # a score floor (`--require`, `--min-completeness`) missed, whatever the checks did


def _names(values: list[str]) -> list[str]:
    return [name.strip() for value in values for name in value.split(",") if name.strip()]


def _relative_directory(value: str) -> PurePosixPath:
    return PurePosixPath(Path(value).as_posix())


def _mebibytes(value: str) -> int:
    """A positive size in MiB, as bytes."""
    try:
        size = float(value)
    except ValueError:
        size = 0
    if not size > 0:
        raise argparse.ArgumentTypeError(f"expected a positive number of MiB, got {value!r}")
    return int(size * 1024 * 1024)


def _percent(value: str) -> float:
    """A share from 0 to 100."""
    try:
        share = float(value)
    except ValueError:
        share = -1.0
    if not 0 <= share <= 100:
        raise argparse.ArgumentTypeError(f"expected a percent from 0 to 100, got {value!r}")
    return share


# What --map, --facts and --answers print.
_DUMPS = {
    "map": "the detected project structure",
    "facts": "the facts found about the project",
    "answers": "the answers to every question about the project",
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="project_validator",
        description=(
            "Score how well a project's engineering practices are enforced, from its build, CI and tool configuration."
        ),
    )
    parser.add_argument("path", nargs="?", default=".", type=Path, help="project to validate (default: .)")
    parser.add_argument("--version", action="version", version=f"project_validator {__version__}")
    _add_listing_options(parser)
    parser.add_argument("--only", action="append", default=[], metavar="CHECKS", help="run only these checks")
    parser.add_argument("--skip", action="append", default=[], metavar="CHECKS", help="do not run these checks")
    _add_output_options(parser)
    _add_score_options(parser)
    _add_comparison_options(parser)
    _add_scope_options(parser)
    parser.add_argument("--strict", action="store_true", help="treat warnings as failures")
    parser.add_argument(
        "--plugin-dir", action="append", default=[], type=Path, metavar="DIR", help="load extra plugins from DIR/*.py"
    )
    _add_check_options(parser)
    return parser


def _add_listing_options(parser: argparse.ArgumentParser) -> None:
    """Options that print information and exit."""
    parser.add_argument(
        "--support-matrix",
        action="store_true",
        help="print what each check recognises for each ecosystem (markdown; as JSON with --format json) and exit",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="list the checks (as JSON: with what each applies to; as markdown: a table with the same)",
    )
    for name, what in _DUMPS.items():
        parser.add_argument(f"--{name}", action="store_true", help=f"print {what} as JSON and exit")
    parser.add_argument(
        "--explain",
        metavar="CHECK",
        help="explain a check: what it looks for, why it matters, and the tools it recognises for each language",
    )


def _add_scope_options(parser: argparse.ArgumentParser) -> None:
    """Options choosing which code is judged, and as what."""
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        type=_relative_directory,
        metavar="DIR",
        help="leave DIR, relative to the project, out of the validation, for trying things; the project names its test "
        f"data in {FILE_NAME}",
    )
    parser.add_argument(
        "--auxiliary",
        action="append",
        default=[],
        metavar="WHAT",
        help="judge this code as auxiliary, not the product's: by role (tooling, docs, example, benchmark, test), "
        "language or ecosystem (python, c++), or directory (scripts/); labelled, it weighs half; "
        "may be repeated; for trying things: the project names its auxiliary code in " + FILE_NAME,
    )
    parser.add_argument(
        "--primary",
        action="append",
        default=[],
        metavar="WHAT",
        help="judge only this code as the product's, every other language's as auxiliary: by language or ecosystem "
        "(python, c++) or directory (src/); formats are judged as they are; may be repeated; not with --auxiliary",
    )


def _add_output_options(parser: argparse.ArgumentParser) -> None:
    """Output options."""
    parser.add_argument(
        "--format",
        choices=("text", "json", "markdown", "html"),
        default="text",
        help="output format (text: in color with rich on a terminal; markdown: a grid of checks by language, for a "
        "job summary; html: the self-contained HTML report)",
    )
    parser.add_argument(
        "--html", type=Path, metavar="FILE", help="also write the self-contained HTML report of the findings to FILE"
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="show every detail, the checks that do not apply and the stages"
    )
    parser.add_argument(
        "--tui", action="store_true", help="browse the results and the facts interactively (needs textual)"
    )
    parser.add_argument(
        "--color", choices=("auto", "always", "never"), default="auto", help="color the text output (needs rich)"
    )


def _add_score_options(parser: argparse.ArgumentParser) -> None:
    """Tooling score options: printing it, and its floors."""
    parser.add_argument(
        "--score",
        action="store_true",
        help="also score the project's tooling: the share of the quality gates that apply to it that are in place "
        "(100%%: all of them; extra credit above for complementary tools), and the next steps (the statuses and exit "
        "code do not change)",
    )
    parser.add_argument(
        "--require",
        action="append",
        default=[],
        metavar="CHECKS",
        help="exit 3 unless every slot of these checks is in place (a check that applies nowhere is met)",
    )
    parser.add_argument(
        "--require-tier",
        choices=("core",),
        help="core: decide the exit by product code alone, leaving out auxiliary code (tests, the documentation "
        "site, what --auxiliary names); the report and score still show it",
    )
    parser.add_argument(
        "--min-completeness",
        type=_percent,
        metavar="PERCENT",
        help="exit 3 unless the score, the weighted share of the gates in place without extra credit, is at least "
        "this (0 to 100)",
    )


def _add_comparison_options(parser: argparse.ArgumentParser) -> None:
    """Options comparing the score with an earlier one (upstream #295)."""
    parser.add_argument(
        "--compare",
        type=Path,
        metavar="BEFORE.json",
        help="say what changed since the score an earlier run wrote (--format json --score): what each gate loses "
        "first, then what it gains",
    )
    parser.add_argument(
        "--no-regression",
        action="store_true",
        help="with --compare, fail when any gate lost ground: it fills less, is no longer known, no longer runs a "
        "tool, or is new and not in place",
    )


def _add_check_options(parser: argparse.ArgumentParser) -> None:
    """Options changing what some checks do (see `Options`)."""
    parser.add_argument(
        "--max-file-size",
        type=_mebibytes,
        default=DEFAULT_MAX_FILE_SIZE,
        metavar="MIB",
        help="committed files larger than this belong in Git LFS or DVC (default: 5)",
    )
    parser.add_argument(
        "--allow-official-tags", action="store_true", help="let actions from actions/ and github/ be pinned to tags"
    )
    parser.add_argument(
        "--local-checks",
        metavar="SCRIPT",
        help="without CI, read this script as the pipeline (by default, a check script or task is looked for)",
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="first fetch from GitHub the other repositories' workflows and actions CI names, into the cache judging "
        "reads (else the network is never used)",
    )
    parser.add_argument(
        "--allow-unknown",
        action="store_true",
        help="judge by what could be read when an answer depends on configuration that could not be (else an error)",
    )


def _options(arguments: argparse.Namespace) -> Options:
    return Options(
        max_file_size=arguments.max_file_size,
        allow_official_tags=arguments.allow_official_tags,
        allow_unknown=arguments.allow_unknown,
        local_checks=arguments.local_checks,
        fetch=arguments.fetch,
    )


def report_dicts(reports: list[Report]) -> list[dict[str, object]]:
    """The reports as `--format json` prints them: each check's result and its places, with ids and detail
    locations (`core.Detail`)."""
    return [
        {
            "id": check_id(report.check.name),
            "check": report.check.name,
            "status": str(report.result.status),
            "message": report.result.message,
            "details": _detail_dicts(report.result.details),
            "places": [
                {
                    "id": place_id(report.check.name, place.ecosystem, place.unit, auxiliary=bool(place.auxiliary)),
                    "ecosystem": place.ecosystem,
                    "unit": place.unit,
                    "status": str(place.result.status),
                    "message": place.result.message,
                    "details": _detail_dicts(place.result.details),
                    "tools": list(place.tools),
                    "auxiliary": list(place.auxiliary),
                }
                for place in report.result.places
            ],
        }
        for report in reports
    ]


def _detail_dicts(details: Sequence[str]) -> list[dict[str, object]]:
    return [Detail.of(detail).as_dict() for detail in details]


# Each JSON output's format version (upstream #337). A format change bumps its version and is noted in the changelog;
# schemas are in `project_validator/schemas` (upstream #467).
JSON_FORMATS = {
    "results": "12",
    "facts": "2",
    "answers": "2",
    "map": "1",
    "checks": "1",
    "support-matrix": "1",
    "project-reports": "1",
}


def versioned(kind: str, payload: object, **beside: object) -> dict[str, object]:
    """A JSON output tagged with its format and version, the payload under the format's name."""
    return {"format": kind, "version": JSON_FORMATS[kind], kind: payload, **beside}


def _use_color(choice: str) -> bool:
    if choice == "auto":
        return sys.stdout.isatty() and "NO_COLOR" not in os.environ
    return choice == "always"


def _format_list(checks: Sequence[Check]) -> str:
    width = max((len(c.name) for c in checks), default=0)
    return "\n".join(f"{c.name:<{width}}  {c.description}" for c in checks)


def _format_list_markdown(checks: Sequence[Check]) -> str:
    """The checks as a Markdown table, with the ecosystems each applies to."""
    rows = [
        f"| `{c.name}` | {', '.join(applies_to(c)) or 'every project'} | {c.description.replace('|', chr(92) + '|')} |"
        for c in checks
    ]
    return "\n".join(["| Check | Applies to | Passes when |", "|---|---|---|", *rows])


def check_list(checks: Sequence[Check]) -> list[dict[str, object]]:
    """Each check and the ecosystems it judges; an empty `applies_to` means every project."""
    return [{"check": c.name, "description": c.description, "applies_to": list(applies_to(c))} for c in checks]


def _print_listing(checks: Sequence[Check], arguments: argparse.Namespace) -> None:
    """What --list or --support-matrix prints."""
    as_json = arguments.format == "json"
    if arguments.list:
        if as_json:
            print(json.dumps(versioned("checks", check_list(checks)), indent=2))
        else:
            print(_format_list_markdown(checks) if arguments.format == "markdown" else _format_list(checks))
        return
    matrix = support_matrix(checks)
    shown = json.dumps(versioned("support-matrix", as_dict(matrix)), indent=2) if as_json else render(matrix)
    print(shown, end="\n" if as_json else "")


def _usage_error(parser: argparse.ArgumentParser, message: str) -> int:
    print(f"{parser.prog}: error: {message}", file=sys.stderr)
    return EXIT_USAGE


def _results_json(analysis: Analysis, *, scored: bool, compared: Comparison | None = None) -> dict[str, object]:
    """`--format json`: results, unjudged `about` details, the notes, and the score and comparison when asked for."""
    beside: dict[str, object] = {
        "about": [detail.as_dict() for detail in analysis.about],
        "notes": [note.as_dict() for note in analysis.notes],
    }
    if scored and analysis.score is not None:
        beside["score"] = analysis.score.as_dict()
    if compared is not None:
        beside["compared"] = compared.as_dict()
    return versioned("results", report_dicts(list(analysis.reports)), **beside)


def _markdown(analysis: Analysis, *, scored: bool) -> str:
    """`--format markdown`: the optional score, the results grid, unjudged details, then the notes."""
    where = where_from(os.environ, analysis.git)
    shown = render_grid(list(analysis.reports), scored=analysis.score if scored else None, where=where)
    for lines in (text_view.about_lines(analysis), text_view.notes_lines(analysis)):
        if lines:
            listed = (f"- {line.strip().removeprefix('- ')}" for line in lines[1:])
            shown += "\n" + "\n".join([f"**{lines[0].removesuffix(':')}**", "", *listed]) + "\n"
    return shown


def _print_analysis(analysis: Analysis, arguments: argparse.Namespace, compared: Comparison | None = None) -> None:
    """Print the analysis, write the `--html` report, and print the `--compare` changes (inside the JSON for JSON)."""
    if arguments.html is not None:
        arguments.html.write_text(html_view.render(analysis), encoding="utf-8")
    if arguments.format == "json":
        print(json.dumps(_results_json(analysis, scored=arguments.score, compared=compared), indent=2))
        return
    if arguments.format == "html":
        print(html_view.render(analysis), end="")
    elif arguments.format == "markdown":
        print(_markdown(analysis, scored=arguments.score), end="")
    elif _use_color(arguments.color) and console_view.available():
        console_view.render(analysis, sys.stdout, verbose=arguments.verbose)
    else:
        if _use_color(arguments.color):
            print("note: install rich for colored output (pip install project_validator[pretty])", file=sys.stderr)
        print(text_view.render(analysis, scored=arguments.score))
    if compared is not None and arguments.format != "html":
        print("\n" + "\n".join(compared.lines(str(arguments.compare), markdown=arguments.format == "markdown")))


def _progress(arguments: argparse.Namespace) -> contextlib.AbstractContextManager[Observer | None]:
    """Progress on stderr, when it is a terminal and rich is installed."""
    if arguments.tui or not sys.stderr.isatty() or not console_view.available() or arguments.color == "never":
        return contextlib.nullcontext(None)
    return ProgressView(sys.stderr)


def _dump(context: Context, arguments: argparse.Namespace) -> object:
    """What --facts, --answers or --map prints."""
    if arguments.facts:
        return versioned("facts", context.facts.as_dicts())
    if arguments.answers:
        return versioned("answers", answers(context))
    return versioned("map", context.structure.as_dict())


def _check_scope(arguments: argparse.Namespace) -> None:
    """Raise `ValueError` for unknown --auxiliary/--primary names, both given, or a repository file that is not
    allowed; keep the file's entries as `arguments.named`."""
    if arguments.primary and arguments.auxiliary:
        raise ValueError("--primary and --auxiliary cannot be given together")
    Selectors.parse(arguments.auxiliary, primary=arguments.primary)
    arguments.named = read_named(arguments.path.resolve())


def _project(arguments: argparse.Namespace) -> Project:
    return Project(
        arguments.path.resolve(),
        frozenset(arguments.exclude),
        tuple(arguments.auxiliary),
        primary=tuple(arguments.primary),
        named=arguments.named,
    )


def deprecated_main(argv: Sequence[str] | None = None) -> int:
    """The deprecated `project-validator` command: warns, then runs `main`."""
    print("`project-validator` is deprecated: run `project_validator`", file=sys.stderr)
    return main(argv)


def _path_problem(arguments: argparse.Namespace) -> str | None:
    """What is wrong with the project path or `--local-checks` script, or None."""
    if not arguments.path.is_dir():
        return f"{arguments.path} is not a directory"
    if arguments.local_checks is not None and not (arguments.path / arguments.local_checks).is_file():
        return f"--local-checks {arguments.local_checks} is not a file of the project"
    return None


def _utf8_output() -> None:
    """Reports piped or redirected are UTF-8 files, whatever the locale's code page (Windows' cp1252 has no ✅)."""
    if not sys.stdout.isatty() and isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    _utf8_output()
    parser = _parser()
    arguments = parser.parse_args(argv)
    try:
        plugins = discover(arguments.plugin_dir)
        selected = select(plugins.checks, _names(arguments.only), _names(arguments.skip))
        arguments.require = _required(plugins.checks, selected, _names(arguments.require))
        _check_scope(arguments)
    except (PluginError, SelectionError, ValueError) as error:
        parser.print_usage(sys.stderr)
        return _usage_error(parser, str(error))

    if arguments.list or arguments.support_matrix:
        _print_listing(plugins.checks, arguments)
        return EXIT_SUCCESS
    if arguments.explain:
        return _explain(parser, plugins.checks, arguments.explain)
    for required in (yaml_support, gitignore):
        if not required.available():
            return _usage_error(parser, required.MISSING_MESSAGE)
    if problem := _path_problem(arguments):
        return _usage_error(parser, problem)

    context = Context(_project(arguments), plugins.providers, _options(arguments))
    return _run(parser, arguments, context, selected)


def _explain(parser: argparse.ArgumentParser, checks: Sequence[Check], name: str) -> int:
    """`--explain NAME`: what the check asks and why."""
    try:
        (found,) = select(checks, [name])
    except SelectionError as error:
        return _usage_error(parser, str(error))
    print("\n".join(explain(found, tuple(checks)).lines()))
    return EXIT_SUCCESS


def _required(available: Sequence[Check], selected: Sequence[Check], names: list[str]) -> list[str]:
    """The current names of the `--require` checks; unknown or unselected ones are a usage error."""
    if not names:
        return []
    required = [found.name for found in select(available, names)]
    if left_out := sorted(set(required) - {found.name for found in selected}):
        raise SelectionError(f"--require names checks that do not run: {', '.join(left_out)}")
    return required


def _run(
    parser: argparse.ArgumentParser, arguments: argparse.Namespace, context: Context, selected: list[Check]
) -> int:
    """Print a dump or the analysis; return the exit code."""
    if (dump := _unscored(arguments)) and (arguments.require or arguments.min_completeness is not None):
        return _usage_error(parser, f"--require and --min-completeness need the analysis, not {dump}")
    before = _earlier_score(arguments, dump)
    if isinstance(before, str):
        return _usage_error(parser, before)
    if arguments.facts or arguments.map or arguments.answers:
        try:
            print(json.dumps(_dump(context, arguments), indent=2))
        except ExtractionError as failed:
            return _extraction_failed(parser, failed)
        return EXIT_SUCCESS
    if arguments.tui:
        return tui_view.run(context, selected)
    return _judge(parser, arguments, _analyse_with(context, selected, arguments), before)


def _analyse_with(context: Context, selected: list[Check], arguments: argparse.Namespace) -> Analysis:
    """Analyse the `selected` checks, showing progress; the score records `--only` and `--skip` (#935)."""
    with _progress(arguments) as progress:
        found = analyse(context, selected, progress=progress)
    return replace(found, score=_selection_recorded(found.score, arguments))


def _selection_recorded(scored: Score | None, arguments: argparse.Namespace) -> Score | None:
    """`scored` with `--only`, `--skip` and `--require-tier` among the lists given on the command line, so the report
    names them and `--compare` refuses a run that judged other checks or tiers."""
    given = {f"--{option}": names for option in ("only", "skip") if (names := _names(getattr(arguments, option)))}
    if arguments.require_tier is not None:
        given["--require-tier"] = [arguments.require_tier]
    if scored is None or not given:
        return scored
    listed = scored.scope.get(COMMAND_LINE_KEY)
    lists = {**(listed if isinstance(listed, Mapping) else {}), **given}
    return replace(scored, scope={**scored.scope, COMMAND_LINE_KEY: lists})


def _judge(
    parser: argparse.ArgumentParser,
    arguments: argparse.Namespace,
    analysis: Analysis,
    before: Mapping[str, object] | None,
) -> int:
    """Print the analysis and comparison; the exit code covers the checks, score floors and `--no-regression`: a
    missed floor exits 3 even when a check also fails, so a CI gate on the floor can tell it apart."""
    try:
        compared = None if before is None or analysis.score is None else compare(before, analysis.score)
    except ComparisonError as error:  # the runs judged different code or checks
        return _usage_error(parser, str(error))
    _print_analysis(analysis, arguments, compared)
    if (cause := analysis.error) is not None:
        return _extraction_failed(parser, cause)
    reports = product_only(analysis.reports) if arguments.require_tier == "core" else list(analysis.reports)
    passed = succeeded(reports, strict=arguments.strict)
    held = _holds_ground(parser, arguments, compared)
    if not _meets_floors(parser, arguments, analysis):
        return EXIT_FLOOR
    return EXIT_SUCCESS if held and passed else EXIT_FAILURE


def _earlier_score(arguments: argparse.Namespace, dump: str) -> Mapping[str, object] | str | None:
    """The `--compare` score, loaded before the analysis, or an error message."""
    if arguments.no_regression and arguments.compare is None:
        return "--no-regression needs --compare BEFORE.json"
    if arguments.compare is None:
        return None
    if dump:
        return f"--compare and --no-regression need the analysis, not {dump}"
    try:
        found = earlier(arguments.compare)
        check_version(found)
    except ComparisonError as error:
        return str(error)
    return found


def _holds_ground(parser: argparse.ArgumentParser, arguments: argparse.Namespace, compared: Comparison | None) -> bool:
    """Whether `--no-regression` is met; reports each regression on stderr."""
    if not arguments.no_regression or compared is None:
        return True
    for change in compared.regressions:
        print(f"{parser.prog}: regressed since the earlier score: {change.describe()}", file=sys.stderr)
    return not compared.regressions


def _unscored(arguments: argparse.Namespace) -> str:
    """The option replacing the analysis (so no score), or ""."""
    return next((f"--{name}" for name in ("facts", "map", "answers", "tui") if getattr(arguments, name)), "")


def _meets_floors(parser: argparse.ArgumentParser, arguments: argparse.Namespace, analysis: Analysis) -> bool:
    """Whether the score meets `--require` and `--min-completeness`; reports why not on stderr."""
    assert analysis.score is not None  # noqa: S101 - a run that raised nothing is scored
    short = shortfalls(
        analysis.score,
        analysis.reports,
        require=arguments.require,
        min_completeness=arguments.min_completeness,
        product=arguments.require_tier == "core",
    )
    for reason in short:
        print(f"{parser.prog}: score below its floor: {reason}", file=sys.stderr)
    return not short


def _extraction_failed(parser: argparse.ArgumentParser, failed: ExtractionError) -> int:
    """Report the extraction failure behind every "not judged" result, with its traceback."""
    print(f"{parser.prog}: error: {failed}", file=sys.stderr)
    traceback.print_exception(failed.error, file=sys.stderr)
    return EXIT_FAILURE
