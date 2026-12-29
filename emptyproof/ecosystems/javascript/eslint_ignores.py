"""The files ESLint's own settings exclude (upstream #333).

Read from `.eslintignore`, an eslintrc's (or package.json `eslintConfig`'s) `ignorePatterns`, and a flat config's
global ignores: `globalIgnores([...])` or an object holding only `ignores`. An `ignores` beside other keys only
scopes that object's rules, so it does not narrow the run.

Ignore files follow .gitignore: a pattern with no slash except a trailing one matches anywhere below the file; others
are anchored at the file. Flat config patterns are anchored at the config (except `**/` ones); `--ignore-pattern`
ones where eslint runs.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import PurePosixPath

from emptyproof import yaml_support
from emptyproof.ecosystems.javascript import ESLINT_CONFIG_FILES, PACKAGE_JSON
from emptyproof.facts import Setting
from emptyproof.facts.settings import SettingsReader, settings
from emptyproof.facts.tools import ANCHORED, Scoping
from emptyproof.tools.ignore_files import ignore_file, ignored_by, split_patterns

_TOOL = "eslint ignores"

_STRING = re.compile(r"""(["'`])((?:(?!\1)[^\\]|\\.)*)\1""")
_GLOBAL_IGNORES = re.compile(r"\bglobalIgnores\(\s*\[([^\]]*)\]")
_IGNORES_ALONE = re.compile(r"\{\s*[\"']?ignores[\"']?\s*:\s*\[([^\]]*)\]\s*,?\s*\}")
_IGNORE_PATTERNS = re.compile(r"[\"']?ignorePatterns[\"']?\s*:\s*\[([^\]]*)\]")


def _strings(arrays: Iterator[re.Match[str]]) -> Iterator[str]:
    for array in arrays:
        yield from (match.group(2) for match in _STRING.finditer(array.group(1)))


def _read_config(path: str, text: str) -> Iterator[Setting]:
    name = PurePosixPath(path).name
    if name.startswith("eslint.config."):
        arrays = (*_GLOBAL_IGNORES.finditer(text), *_IGNORES_ALONE.finditer(text))
        return settings(_TOOL, path, split_patterns(_strings(iter(arrays)), gitignore=False))
    if name == PACKAGE_JSON or name.endswith((".yaml", ".yml")) or name == ".eslintrc":
        return settings(_TOOL, path, split_patterns(_document_patterns(name, text), gitignore=True))
    return settings(_TOOL, path, split_patterns(_strings(_IGNORE_PATTERNS.finditer(text)), gitignore=True))


def _document_patterns(name: str, text: str) -> Iterator[str]:
    """The `ignorePatterns` of a JSON or YAML eslintrc, or of package.json's `eslintConfig`."""
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError:
        return
    if name == PACKAGE_JSON:
        document = document.get("eslintConfig") if isinstance(document, dict) else None
    found = document.get("ignorePatterns") if isinstance(document, dict) else None
    if isinstance(found, str):
        yield found
    elif isinstance(found, list):
        yield from (str(pattern) for pattern in found)


ESLINT_IGNORE_FILE = ignore_file(".eslintignore", ".eslintignore", _TOOL)
ESLINT_IGNORES = SettingsReader(name=_TOOL, files=(*ESLINT_CONFIG_FILES, PACKAGE_JSON), read=_read_config)
# Files eslint ignores are also outside its rules that other practices ask for.
_ESLINT_RUNS = ("eslint", "eslint's max-lines-per-function", "eslint-plugin-security")
ESLINT_IGNORED_ANYWHERE, ESLINT_IGNORED_HERE = ignored_by(_TOOL, _ESLINT_RUNS)
# `--ignore-pattern` patterns are anchored where eslint runs.
ESLINT_IGNORE_PATTERN = Scoping(tools=_ESLINT_RUNS, settings=_TOOL, options=("--ignore-pattern",), how=ANCHORED)
