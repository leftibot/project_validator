"""License policy: the project has license files of known licenses, and its manifests declare the same."""

from __future__ import annotations

from project_validator.core import Detail, Result
from project_validator.questions.license import LicenseAnswer
from project_validator.words import counted

HINT = "add a LICENSE file with the text of a license (see https://choosealicense.com)"


def _unrecognised(answer: LicenseAnswer) -> Result:
    """Warn on an unrecognised license file, naming the licenses the other files hold."""
    others = f" (the others hold {', '.join(sorted(found))})" if (found := answer.licenses()) else ""
    return Result.warned(
        f"the license in {', '.join(answer.unrecognised())} is not recognised{others}",
        "use the license's standard text, or add an SPDX-License-Identifier line",
        cause="core-only",
    )


def _based_on(answer: LicenseAnswer) -> Result:
    """Warn on a license with a further condition of the project's (EnergyPlus's naming clause): no recognised text,
    its core without the rest (#789)."""
    return Result.warned(
        "; ".join(
            f"{path} holds a license based on {base}, with a further condition" for path, base in answer.based_on
        ),
        *(Detail.whole(path) for path, _ in answer.based_on),
        "a further condition makes it no standard license: drop it, or name it where users of the project look",
        cause="core-only",
    )


def _mismatched(answer: LicenseAnswer) -> Result:
    return Result.warned(
        "the manifest declares another license than the license files",
        *(
            Detail(
                f"{found.manifest} declares {found.declared}, but the license files are "
                f"{', '.join(sorted(found.licenses))}",
                file=found.manifest,
            )
            for found in answer.mismatches
        ),
        "make the manifest's license and the license files agree",
        cause="core-only",
    )


def _names_only(answer: LicenseAnswer) -> Result:
    """Warn on a license file that only names its license (`MIT`): no text, no grant (upstream #480)."""
    paths = [path for path, _ in answer.names_only]
    names = sorted(frozenset().union(*(licenses for _, licenses in answer.names_only)))
    return Result.warned(
        f"{', '.join(paths)} only {'names' if len(paths) == 1 else 'name'} the license ({', '.join(names)}); the "
        "license text is missing",
        "put the license's full text in the file (https://choosealicense.com has each), or in REUSE's "
        "LICENSES/<identifier>.txt",
        *map(Detail.whole, paths),
        cause="core-only",
    )


def _declared_alone(answer: LicenseAnswer) -> Result:
    """Warn on a license only a manifest declares, with no license file to hold its text (upstream #487)."""
    declared = "; ".join(f"{path} declares {expression}" for path, expression in answer.declarations)
    return Result.warned(
        f"no license file; {declared}, without its text",
        HINT,
        *map(Detail.whole, dict.fromkeys(path for path, _ in answer.declarations)),
        cause="core-only",
    )


def _readme_alone(answer: LicenseAnswer) -> Result:
    """Warn on a license only the README names, with no license file to hold its text (upstream #595)."""
    said = "; ".join(f"{path} says the project is under {', '.join(sorted(found))}" for path, found in answer.readme)
    return Result.warned(
        f"no license file; {said}, without its text",
        HINT,
        *(Detail.whole(path) for path, _ in answer.readme),
        cause="core-only",
    )


def _licensed(answer: LicenseAnswer) -> Result:
    """Pass, naming the license files and those with a project preface before the license text."""
    return Result.passed(
        f"the project is licensed under {', '.join(sorted(answer.licenses()))}",
        *(Detail.whole(path) for path, _ in answer.files),
        *(
            Detail(f"{path} has a preface of the project's before the license text", file=path)
            for path in answer.prefaced
        ),
    )


def judge_license(answer: LicenseAnswer, *, allow_unknown: bool) -> Result:
    """No license file fails; warn instead when packages have their own, or a manifest or the README names one.

    An unrecognised file, a file that only names its license, or a manifest that disagrees also warns. Never unknown.
    Each warning is an incomplete property (docs/rules.md section 2).
    """
    del allow_unknown
    return _judged(answer)


def _judged(answer: LicenseAnswer) -> Result:
    if not answer.files:
        return _no_file(answer)
    if answer.unrecognised():
        return _unrecognised(answer)
    if answer.based_on:
        return _based_on(answer)
    if answer.names_only:
        return _names_only(answer)
    if answer.mismatches:
        return _mismatched(answer)
    return _licensed(answer)


def _no_file(answer: LicenseAnswer) -> Result:
    """No license file at the root: what else says how the project is licensed, if anything."""
    if answer.packages:
        names = ", ".join(sorted(answer.packages_licenses())) or "unrecognised licenses"
        return Result.warned(
            f"no license file at the root; {counted(len(answer.packages), 'package license file')} ({names})",
            "add a LICENSE at the root too, so that the repository says how it is licensed",
            *(Detail.whole(path) for path, _ in answer.packages),
            cause="core-only",
        )
    if answer.in_place:
        return Result.warned(
            f"no license file; the manifest declares {', '.join(sorted(answer.in_place))}", HINT, cause="core-only"
        )
    if answer.declarations:
        return _declared_alone(answer)
    if answer.readme:
        return _readme_alone(answer)
    return Result.failed("no license file", HINT)


__all__ = ["HINT", "judge_license"]
