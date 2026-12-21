"""Context shown about a project without judging it (upstream #412): the "About the project" section and `about` in
the JSON. Nothing here affects a result or the score.

Each group is a function of the facts yielding `Detail`s.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from project_validator.about.badges import badges
from project_validator.about.ci import ci_shape, tools
from project_validator.about.dependencies import dependencies
from project_validator.about.detail import Detail
from project_validator.about.discovery import discovery
from project_validator.about.documents import documents
from project_validator.about.history import history
from project_validator.about.inline import inline_comments, suppression_reasons
from project_validator.about.licences import licences
from project_validator.about.named import named_code
from project_validator.about.publishing import publishing
from project_validator.about.size import size
from project_validator.about.versions import versions
from project_validator.core import Context
from project_validator.facts import Facts

# The groups, in the order shown.
GROUPS: tuple[Callable[[Facts], Iterable[Detail]], ...] = (
    named_code,
    versions,
    size,
    dependencies,
    licences,
    history,
    tools,
    inline_comments,
    suppression_reasons,
    ci_shape,
    publishing,
    documents,
    discovery,
)


def about(context: Context) -> tuple[Detail, ...]:
    """Everything shown about the project, group by group, then the README's badges."""
    return (*(detail for group in GROUPS for detail in group(context.facts)), *badges(context))


__all__ = ["GROUPS", "Detail", "about"]
