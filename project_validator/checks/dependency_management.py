"""Dependencies come from a package manager and are locked, rather than copied into the repository."""

from __future__ import annotations

import re
from dataclasses import replace
from functools import partial
from pathlib import PurePosixPath

from project_validator.core import Check, Context, Placed, Result, Status
from project_validator.facts.dependencies import known_package_managers
from project_validator.facts.roles import VENDOR_DIRECTORIES
from project_validator.judging import answered_check
from project_validator.named import FILE_NAME
from project_validator.policy.dependencies import judge_dependencies
from project_validator.questions.dependencies import dependency_management as dependency_answers

SUBMODULES = ".gitmodules"
VENDOR_HINT = "fetch third-party code with the ecosystem's package manager instead of committing a copy of it"


def _languages() -> frozenset[str]:
    return frozenset().union(*(manager.languages for manager in known_package_managers()))


def _vendored(context: Context) -> list[str]:
    """Top-level directories of committed third-party code, what the repository file names vendored, and git
    submodules; package manager output is not."""
    outputs = {output for manager in known_package_managers() for output in manager.vendor_outputs}
    top_level = {path.partition("/")[0] for path in context.tracked_files if "/" in path}
    generated = {PurePosixPath(output).parts[0] for output in outputs if context.committed(output)}
    vendored = [
        f"{name}/"
        for name in VENDOR_DIRECTORIES
        if name in top_level and name not in generated and _holds_code(context, name)
    ]
    named = [f"{path} ({FILE_NAME})" for path in context.project.named.vendored]
    return [*vendored, *named, *((f"git submodules ({SUBMODULES})",) if _submodules(context) else ())]


# Non-code files third-party code ships with.
_NOTICES = re.compile(r"(?:LICEN[CS]E|COPYING|NOTICE|README|AUTHORS|PATENTS)(?:[-._].*)?", re.IGNORECASE)


def _holds_code(context: Context, directory: str) -> bool:
    """Whether a vendor directory holds more than license, readme and similar notices."""
    inside = (path for path in context.tracked_files if path.startswith(f"{directory}/"))
    return any(not _NOTICES.fullmatch(PurePosixPath(path).name) for path in inside)


_SUBMODULE = re.compile(r"\[submodule\b[^\]]*\]([^\[]*)")
_URL = re.compile(r"^\s*url\s*=\s*(\S+)", re.MULTILINE)
# The host and owner of a repository URL: https://host/owner/repo, ssh://git@host/owner/repo, git@host:owner/repo.
_OWNER = re.compile(r"^(?:[\w+]+://)?(?:[^@/]+@)?([^/:]+)[:/]+([^/]+)/")


def _owner(url: str) -> tuple[str, str] | None:
    found = _OWNER.match(url)
    return (found[1].lower(), found[2].lower()) if found else None


def _submodules(context: Context) -> bool:
    """Whether `.gitmodules` declares another project's submodule; a relative URL or the origin's host and owner is
    the project's own."""
    if not context.project.exists(SUBMODULES):
        return False
    own = _owner(origin) if (origin := context.project.origin_url()) else None
    for section in _SUBMODULE.findall(context.project.read_text(SUBMODULES)):
        url = found[1] if (found := _URL.search(section)) else ""
        if not url.startswith(("../", "./")) and (own is None or _owner(url) != own):
            return True
    return False


# The place of committed third-party code, beside the units' places.
VENDORED_CODE = "vendored code"


def _vendored_run(managed: Check, context: Context) -> Result:
    """`managed`'s result, a warning when third-party code is committed."""
    result = managed.run(context)
    # An unknown answer stays unknown, whatever is vendored.
    if not (vendored := _vendored(context)) or result.status is Status.UNKNOWN:
        return result
    # Judgements only pass or warn here, so vendored code makes it a warning, in a place of its own beside the units'
    # (#911).
    committed = f"third-party code is committed ({', '.join(vendored)})"
    warned = Result.warned(f"{committed}; {result.message}", *result.details, VENDOR_HINT, cause="core-only")
    if not result.places:
        return warned
    place = Placed(ecosystem=VENDORED_CODE, unit=".", result=Result.warned(committed, VENDOR_HINT, cause="core-only"))
    return replace(warned, places=(*result.places, place))


_MANAGED = answered_check(
    name="dependency-management",
    description="Dependencies come from a package manager (CPM, vcpkg, uv, Cargo) and are locked, not vendored",
    languages=_languages,
    answers=dependency_answers,
    judge=judge_dependencies,
)
# The answered check, also warning about committed third-party code.
dependency_management = replace(_MANAGED, run=partial(_vendored_run, _MANAGED))
del _MANAGED  # one check of this name: discovery takes every check of the module
