"""Gathering the files whose text a rule searches for evidence."""

from __future__ import annotations

import re
from collections.abc import Iterable

from emptyproof.core import Context
from emptyproof.facts.manifests import Unreadable, nested, read_json


def json_value(context: Context, path: str, *keys: str, comments: bool = False) -> object:
    """The value at `keys` in JSON file `path` (JSONC with `comments`): None if missing, `Unreadable` if the file
    does not parse."""
    if not context.project.exists(path):
        return None
    value = read_json(context.project.read_text(path), comments=comments)
    return value if isinstance(value, Unreadable) else nested(value, *keys)


# pre-commit's configuration: a hook it runs counts as evidence like a CI step.
PRE_COMMIT_CONFIGURATION = (".pre-commit-config.yaml", ".pre-commit-config.yml")
# devenv's module: its `git-hooks` (`pre-commit` before devenv 1.4) become pre-commit hooks when its shell starts.
DEVENV = "devenv.nix"
DEVENV_HOOKS = frozenset({"git-hooks", "pre-commit"})


# Where forges look for community documents (SECURITY.md, ...).
DOCUMENT_DIRECTORIES = ("", ".github", "docs")


# A README, in any documentation markup.
README = re.compile(r"README(?:\.(?:md|markdown|mkd|mdown|rst|txt|adoc|asciidoc|org|textile|pod|rdoc))?", re.IGNORECASE)


def documents(context: Context, name: re.Pattern[str], directories: Iterable[str] = DOCUMENT_DIRECTORIES) -> list[str]:
    """The files in `directories` whose whole name matches `name`, in the order of `directories`."""
    found = []
    for directory in directories:
        folder = context.project.root / directory
        if folder.is_dir():
            names = sorted(entry.name for entry in folder.iterdir() if entry.is_file() and name.fullmatch(entry.name))
            found += [f"{directory}/{entry}" if directory else entry for entry in names]
    return found
