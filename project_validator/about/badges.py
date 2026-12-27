"""The README's badges: whether the build passes and how the code fares, shown without a status (#933)."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

from project_validator.about.detail import Detail
from project_validator.ci import CiProvider
from project_validator.core import Context
from project_validator.evidence import README, documents
from project_validator.text import matching_names, pattern
from project_validator.tools.coverage_services import UPLOADED_SERVICES, uploads

QUALITY_BADGES = (
    pattern("Codecov", r"codecov\.io/\S+(?:badge|graph|coverage\.svg)|img\.shields\.io/codecov/|badgen\.net/codecov/"),
    pattern(
        "Coveralls", r"coveralls\.io/repos/\S+badge|img\.shields\.io/coveralls(?:Coverage)?/|badgen\.net/coveralls/"
    ),
    pattern("SonarCloud", r"sonarcloud\.io/api/project_badges/|img\.shields\.io/sonar/"),
    pattern("Codacy", r"(?:app|api)\.codacy\.com/project/badge/|img\.shields\.io/codacy/"),
    pattern("Code Climate", r"(?:api\.)?codeclimate\.com/\S*badges/|img\.shields\.io/codeclimate/"),
    pattern("DeepSource", r"(?:app\.)?deepsource\.(?:io|com)/\S+\.svg"),
    pattern("Scrutinizer", r"scrutinizer-ci\.com/\S+/badges/|img\.shields\.io/scrutinizer/"),
    pattern("Coverity Scan", r"scan\.coverity\.com/projects/\S+/badge\.svg|img\.shields\.io/coverity/"),
    pattern(
        "OpenSSF Scorecard",
        r"api\.(?:scorecard\.dev|securityscorecards\.dev)/projects/\S+/badge|img\.shields\.io/ossf-scorecard/",
    ),
    pattern(
        "OpenSSF Best Practices", r"(?:bestpractices\.dev|bestpractices\.coreinfrastructure\.org)/projects/\d+/badge"
    ),
)
# What an HTML comment hides is not shown.
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# What replaces a hidden comment or a dropped URL: any text holding no badge would do.
_GONE = ""
_URL = re.compile(r"https?://[^\s)\]>\"']+")
# A badge URL's repository: github.com/<owner>/<repo>, or a service's github/, gh/ or travis/<owner>/<repo> path.
_SEGMENT = re.compile(r"[/?&=#]")
_TABLE_ROW = re.compile(r"^[ \t]*\|.*\|[ \t]*$", re.MULTILINE)
# A reference-style link's definition (`[kc]: https://...`) and a use of one (`[![][kc]][k4]`).
_DEFINITION = re.compile(r"^[ \t]*\[([^\]]+)\]:[ \t]*(\S+)", re.MULTILINE)
_REFERENCE = re.compile(r"\]\[([^\]]+)\]")
_REPOSITORY = re.compile(r"(?:github\.com[/:]|/(?:github|gh|travis)/)[\w.-]+/([\w.-]+?)(?:\.git)?(?=[/?#]|$)")


def badges(context: Context) -> Iterator[Detail]:
    """The first README's CI and quality badges, and those that show nothing of the project (`_stale`); nothing
    without one."""
    readmes = documents(context, README)
    if not readmes:
        return
    readme = readmes[0]
    text = _others_removed(_COMMENT.sub(_GONE, context.project.read_text(readme)), context)
    used = {found.provider.name for found in context.ci_files}
    shown = {
        provider.name: matching_names((text,), provider.badges) for provider in context.providers if provider.badges
    }
    ci = [name for provider in context.providers for name in shown.get(provider.name, ()) if _shows(provider, used)]
    quality = matching_names((text,), QUALITY_BADGES)
    words = [
        *([f"CI: {', '.join(ci)}"] if ci else []),
        *([f"quality: {', '.join(quality)}"] if quality else []),
        *_stale(context, shown, used, quality),
    ]
    if words:
        yield Detail(group="Badges", subject=readme, text="; ".join(words), data={"ci": ci, "quality": quality})


def _stale(context: Context, shown: Mapping[str, list[str]], used: set[str], quality: list[str]) -> list[str]:
    """Why badges show nothing of the project: a CI it does not configure, or a coverage service no CI step uploads
    to (#723)."""
    uploaded = uploads(context.facts)
    return [
        *(
            f"the {name} badge is of a CI the project does not configure"
            for provider in context.providers
            if not _shows(provider, used)
            for name in shown.get(provider.name, ())
        ),
        *(
            f"the {name} badge is of a service no CI step uploads to"
            for name in quality
            if name in UPLOADED_SERVICES and name not in uploaded
        ),
    ]


def _others_removed(text: str, context: Context) -> str:
    """`text` without other projects' badges in a comparison table: in a table row whose URLs name two or more
    repositories, a URL lacking the origin's repository name is dropped. Only the name is compared, so a fork keeps
    its upstream's badges; badges outside such tables are kept."""
    origin = _REPOSITORY.search(url) if (url := context.project.origin_url()) else None
    if origin is None:
        return text
    name = origin[1].lower()
    references = dict(_DEFINITION.findall(text))
    foreign: set[str] = set()
    for row in _TABLE_ROW.findall(text):
        urls = [*_URL.findall(row), *(references[ref] for ref in _REFERENCE.findall(row) if ref in references)]
        repositories = {found[0].casefold() for url in urls if (found := _REPOSITORY.search(url))}
        if len(repositories) > 1:
            foreign.update(url for url in urls if name not in _segments(url))
    return _URL.sub(lambda url: _GONE if url[0] in foreign else url[0], text)


def _segments(url: str) -> set[str]:
    return {segment.lower().removesuffix(".git") for segment in _SEGMENT.split(url)}


def _shows(provider: CiProvider, used: set[str]) -> bool:
    """Whether `provider` is the project's CI: configured here, or configurable elsewhere."""
    return provider.configured_elsewhere or provider.name in used
