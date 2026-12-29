"""The project has a license file of a known license, matching the manifests."""

from __future__ import annotations

from emptyproof.core import Context, Result, repository_check
from emptyproof.policy.license import judge_license
from emptyproof.questions.license import license_answer


@repository_check(name="license", description="The project has a license file of a known license")
def license_(context: Context) -> Result:
    return judge_license(license_answer(context.facts), allow_unknown=context.options.allow_unknown)
