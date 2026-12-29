"""Context shown about a project without judging it (upstream #412): the "About the project" section and `about` in
the JSON. Nothing here affects a result or the score. What the project could also use is among the notes (#686).

Each group is a function of the facts yielding `Detail`s.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from emptyproof.about.badges import badges
from emptyproof.about.ci import ci_shape, tools
from emptyproof.about.dependencies import dependencies
from emptyproof.about.detail import Detail
from emptyproof.about.documents import documents
from emptyproof.about.history import history
from emptyproof.about.inline import inline_comments, suppression_reasons
from emptyproof.about.licences import licences
from emptyproof.about.named import named_code
from emptyproof.about.publishing import publishing
from emptyproof.about.size import size
from emptyproof.about.versions import versions
from emptyproof.core import Context
from emptyproof.facts import Facts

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
)


def about(context: Context) -> tuple[Detail, ...]:
    """Everything shown about the project, group by group, then the README's badges."""
    return (*(detail for group in GROUPS for detail in group(context.facts)), *badges(context))


__all__ = ["GROUPS", "Detail", "about"]
