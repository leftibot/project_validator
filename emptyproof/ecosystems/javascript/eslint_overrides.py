"""ESLint rules switched off (docs/rules.md section 7): `rules` setting a rule to `"off"` or `0`. In an eslintrc's
`overrides` entry, or a flat config object with `files`, each is a per-file `Disabled` with the entry's glob; at an
eslintrc's top, or in a flat config object without `files`, a global one (switched off everywhere).

JSON and YAML eslintrcs (and package.json's `eslintConfig`) are parsed; JavaScript ones are scanned for object
literals holding both `files` and `rules`, with literal strings only.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath

from emptyproof import yaml_support
from emptyproof.ecosystems.javascript import ESLINT_CONFIG_FILES, PACKAGE_JSON
from emptyproof.facts import Setting
from emptyproof.facts.manifests import load_json
from emptyproof.facts.settings import SettingsReader, settings
from emptyproof.facts.suppressions import Disabler, keyed

_TOOL = "eslint overrides"
_OFF = "off"  # the settings key: `off.<glob>` -> the rules off there; `off` alone -> the rules off everywhere

_STRING = re.compile(r"""(["'`])((?:(?!\1)[^\\]|\\.)*)\1""")
_KEY = re.compile(r"""\s*(?:(["'])(?P<quoted>(?:(?!\1)[^\\]|\\.)*)\1|(?P<name>[\w$-]+))\s*:""")
# A severity that switches a rule off: `"off"` or `0`, alone or first in an array.
_SEVERITY_OFF = re.compile(r"""\s*\[?\s*(?:["']off["']|0)\s*(?:[,\]]|$)""")
_OPENERS, _CLOSERS = "{[(", "}])"


def _off(severity: object) -> bool:
    if isinstance(severity, list):
        return bool(severity) and _off(severity[0])
    # YAML 1.1 reads a bare `off` as false.
    return severity in (_OFF, 0)


def _globs(files: object) -> tuple[str, ...]:
    if isinstance(files, str):
        return (files,)
    return tuple(found for item in files for found in _globs(item)) if isinstance(files, list) else ()


def _rules_off(entry: Mapping[object, object]) -> tuple[str, ...]:
    rules = entry.get("rules")
    return tuple(str(name) for name, severity in rules.items() if _off(severity)) if isinstance(rules, Mapping) else ()


def _document_entries(document: object, top: bool = True) -> Iterator[tuple[tuple[str, ...] | None, tuple[str, ...]]]:
    """(globs, rules off) of an eslintrc document's top (globs None: everywhere) and each `overrides` entry, nested
    ones too."""
    if not isinstance(document, Mapping):
        return
    if top:
        yield None, _rules_off(document)
    overrides = document.get("overrides")
    for entry in overrides if isinstance(overrides, list) else ():
        if isinstance(entry, Mapping):
            yield _globs(entry.get("files")), _rules_off(entry)
            yield from _document_entries(entry, top=False)


def _document(name: str, text: str) -> object:
    """A JSON or YAML eslintrc's document (package.json's `eslintConfig`); None when it does not parse."""
    try:
        document = yaml_support.load(text) if name.endswith((".yaml", ".yml")) else _json_or_yaml(text)
    except (ValueError, yaml_support.YamlError):
        return None
    return document.get("eslintConfig") if name == PACKAGE_JSON and isinstance(document, Mapping) else document


def _json_or_yaml(text: str) -> object:
    """JSON with comments; an extensionless `.eslintrc` may be YAML."""
    try:
        return load_json(text, comments=True)
    except ValueError:
        return yaml_support.load(text)


def _masked(text: str) -> str:
    """`text` with comments blanked and string contents replaced, so brackets in them do not count."""
    out = list(text)
    at, quote = 0, ""
    while at < len(text):
        char = text[at]
        if quote:
            if char == "\\":
                out[at] = out[min(at + 1, len(text) - 1)] = "_"
                at += 2
                continue
            if char == quote:
                quote = ""
            else:
                out[at] = "_" if char != "\n" else "\n"
        elif char in "\"'`":
            quote = char
        elif text.startswith("//", at) or text.startswith("/*", at):
            end = text.find("\n" if text[at + 1] == "/" else "*/", at)
            end = len(text) if end < 0 else end + (0 if text[at + 1] == "/" else 2)
            out[at:end] = (" " if found != "\n" else "\n" for found in text[at:end])
            at = end
            continue
        at += 1
    return "".join(out)


def _pairs(masked: str) -> dict[int, int]:
    """Each opening bracket's position -> its closing bracket's (unbalanced ones are left out)."""
    pairs: dict[int, int] = {}
    stack: list[int] = []
    for at, char in enumerate(masked):
        if char in _OPENERS:
            stack.append(at)
        elif char in _CLOSERS and stack:
            pairs[stack.pop()] = at
    return pairs


def _members(masked: str, text: str, start: int, end: int, pairs: Mapping[int, int]) -> dict[str, tuple[int, int]]:
    """The keys of the object literal between `start` and `end` (its braces), each with its value's span."""
    members: dict[str, tuple[int, int]] = {}
    at, segment = start + 1, start + 1
    while at <= end:
        if at == end or masked[at] == ",":
            if (key := _KEY.match(masked, segment, at)) is not None:
                name = text[key.start("quoted") : key.end("quoted")] if key["quoted"] is not None else key["name"]
                members[name] = (key.end(), at)
            segment = at + 1
        elif masked[at] in _OPENERS and at in pairs:
            at = pairs[at]
        at += 1
    return members


def _script_entries(text: str) -> Iterator[tuple[tuple[str, ...] | None, tuple[str, ...]]]:
    """(globs, rules off) of each object literal with `rules` in a JavaScript config; globs None without `files`
    (everywhere)."""
    masked = _masked(text)
    pairs = _pairs(masked)
    for start, end in pairs.items():
        if masked[start] != "{":
            continue
        members = _members(masked, text, start, end, pairs)
        if "rules" not in members:
            continue
        rules_start, rules_end = members["rules"]
        opening = rules_start + len(masked[rules_start:rules_end]) - len(masked[rules_start:rules_end].lstrip())
        if masked[opening : opening + 1] != "{" or opening not in pairs:
            continue
        rules = _members(masked, text, opening, pairs[opening], pairs)
        off = tuple(name for name, (begin, finish) in rules.items() if _SEVERITY_OFF.match(text[begin:finish]))
        if "files" not in members:
            yield None, off
            continue
        files_start, files_end = members["files"]
        yield tuple(found[2] for found in _STRING.finditer(text, files_start, files_end)), off


def _read(path: str, text: str) -> Iterator[Setting]:
    name = PurePosixPath(path).name
    script = name.endswith((".js", ".cjs", ".mjs", ".ts", ".mts", ".cts"))
    entries = _script_entries(text) if script else _document_entries(_document(name, text))
    listed = [(globs, off) for globs, off in entries if off]
    everywhere = tuple(dict.fromkeys(rule for globs, off in listed if globs is None for rule in off))
    found = [(f"{_OFF}.{glob}", off) for globs, off in listed if globs is not None for glob in globs]
    return settings(_TOOL, path, [*([(_OFF, everywhere)] if everywhere else []), *found])


ESLINT_OVERRIDES = SettingsReader(name=_TOOL, files=(*ESLINT_CONFIG_FILES, PACKAGE_JSON), read=_read)
# Which rules find bugs is policy, in policy/diagnostics.toml.
ESLINT_DISABLED = Disabler(tool="eslint", settings=_TOOL, disabled=keyed(_OFF, per_file=(_OFF,)))
