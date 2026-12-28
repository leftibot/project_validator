"""License facts: `LICENSE`/`COPYING` files in any directory, REUSE's `LICENSES/<SPDX>` files, README statements."""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.core import Project
from project_validator.facts import Fact, Facts, Origin
from project_validator.facts.licenses import (
    SPDX_IDENTIFIER,
    LicenseFile,
    LicenseLink,
    OtherHolders,
    ReadmeLicense,
    VendoredLicenseFile,
)
from project_validator.facts.settings import SettingsReader
from project_validator.facts.structure import SourceFile

# LICENSE, LICENSE.md, LICENSE-MIT, LICENCE, COPYING, COPYING.LESSER, UNLICENSE, ...
LICENSE_FILE = re.compile(r"(?:LICEN[CS]E|COPYING|UNLICENSE)(?:[-._].*)?", re.IGNORECASE)
REUSE_DIRECTORY = "LICENSES"

# SPDX identifier -> the opening of its text, lowercase, whitespace collapsed. A license that quotes another comes
# first.
KNOWN_LICENSES = tuple(
    (spdx, re.compile(text))
    for spdx, text in (
        ("AGPL-3.0", r"gnu affero general public license version 3"),
        ("LGPL-3.0", r"gnu lesser general public license version 3"),
        ("LGPL-2.1", r"gnu lesser general public license version 2\.1"),
        ("LGPL-2.0", r"gnu library general public license version 2"),
        ("GPL-3.0", r"gnu general public license version 3"),
        ("GPL-2.0", r"gnu general public license version 2"),
        ("Apache-2.0", r"apache license,? version 2\.0"),
        ("EUPL-1.2", r"european union public licen[cs]e,? v(?:ersion|\.)? ?1\.2"),
        ("EUPL-1.1", r"european union public licen[cs]e,? v(?:ersion|\.)? ?1\.1"),
        ("MPL-2.0", r"mozilla public license,? version 2\.0"),
        ("EPL-2.0", r"eclipse public license -? ?v(?:ersion)? ?2\.0"),
        ("EPL-1.0", r"eclipse public license -? ?v(?:ersion)? ?1\.0"),
        ("LPPL-1.3c", r"latex project public license.*lppl version 1\.3c"),
        ("Artistic-2.0", r"the artistic license 2\.0"),
        # "The same terms as Perl itself": Perl's dual license.
        (
            "Artistic-1.0-Perl OR GPL-1.0-or-later",
            r"terms (?:as|of) (?:the )?perl(?: 5 programming language system)? itself",
        ),
        ("ODbL-1.0", r"open database license \(odbl\)"),
        ("CC-BY-NC-4.0", r"attribution-noncommercial 4\.0 international"),
        ("CC-BY-4.0", r"attribution 4\.0 international"),
        (
            "PostgreSQL",
            r"permission to use, copy, modify, and distribute this software and its documentation for any purpose, "
            r"without fee, and without a written agreement",
        ),
        ("BSL-1.0", r"boost software license -? ?version 1\.0"),
        ("Unlicense", r"this is free and unencumbered software released into the public domain"),
        ("CC0-1.0", r"cc0 1\.0 universal"),
        ("MIT", r"permission is hereby granted, free of charge, to any person obtaining a copy"),
        (
            "BSD-4-Clause",
            r"redistribution and use in source and binary forms.*all advertising materials mentioning features or use",
        ),
        ("BSD-3-Clause", r"redistribution and use in source and binary forms.*neither the name"),
        ("BSD-2-Clause", r"redistribution and use in source and binary forms"),
        ("ISC", r"permission to use, copy, modify, and/?or distribute this software for any purpose .*provided that"),
        ("0BSD", r"permission to use, copy, modify, and/?or distribute this software for any purpose"),
        ("Zlib", r"this software is provided 'as-is', without any express or implied warranty"),
    )
)
# Manifests whose license declaration stands in for a license file (a Data Package's `licenses`, or Dist::Zilla's
# dist.ini, from which the build writes the file).
DECLARED_IN_PLACE_OF_A_FILE = ("datapackage.json", "datapackage.yaml", "datapackage.yml", "dist.ini")
# License files for bundled components, not the package itself: R's `LICENSE.note` (Writing R Extensions).
BUNDLED_NOTES = ("LICENSE.note",)
_QUOTED = re.compile(r"^[ \t]*>[ \t]?", re.MULTILINE)
# How much of a license file is read; known licenses are recognised by their opening.
HEAD_SIZE: int = policy_tables.load("limits")["files"]["license_head"]
_WITH = "WITH"
_OPERATORS = frozenset({"AND", "OR", _WITH})


def base_identifier(spdx: str) -> str:
    """`spdx` without `-only`, `-or-later` or `+`, which a license text cannot show."""
    return re.sub(r"(?:-only|-or-later|\+)$", "", spdx)


def identifiers_in(expression: str) -> frozenset[str]:
    """The licenses an SPDX expression names (`MIT OR Apache-2.0`), without exceptions (`WITH LLVM-exception`)."""
    tokens = re.findall(r"[\w.+-]+", expression)
    exceptions = {following for word, following in itertools.pairwise(tokens) if word == _WITH}
    return frozenset(token for token in tokens if token not in _OPERATORS and token not in exceptions)


def _opening(head: str) -> tuple[int, str] | None:
    """Where in flattened `head` the first known license opens, and its identifier."""
    found = [
        (match.start(), index, spdx)
        for index, (spdx, opening) in enumerate(KNOWN_LICENSES)
        if (match := opening.search(_flat(head)))
    ]
    return (min(found)[0], min(found)[2]) if found else None


def _flat(head: str) -> str:
    """`head` as lowercase words, with Markdown blockquote markers removed."""
    return " ".join(_QUOTED.sub("", head).lower().split())


def recognised(path: str, text: str) -> frozenset[str]:
    """The SPDX identifiers of the licenses in a license file; none when it is not recognised."""
    if PurePosixPath(path).parent.name == REUSE_DIRECTORY:
        return frozenset({PurePosixPath(path).stem})
    return _recognised_text(text[:HEAD_SIZE])


def _recognised_text(head: str) -> frozenset[str]:
    """The SPDX identifiers of the licenses a license text's `head` holds."""
    if identifiers := SPDX_IDENTIFIER.findall(head):
        return frozenset(spdx for expression in identifiers for spdx in identifiers_in(expression))
    found = _opening(head)
    return identifiers_in(found[1]) if found else frozenset()


# BSD-3-Clause's conditions, then what comes before its disclaimer: a further condition when it holds words (#789).
_BEFORE_DISCLAIMER = re.compile(
    r"neither the name.*?without specific prior written permission\.?(.*?)this software is provided by"
)


def based_on(text: str) -> str:
    """The license whose text `text` holds with a further condition of its own (EnergyPlus's naming clause, #789),
    else "". Such a text is no recognised license: its core without the rest (docs/rules.md section 2)."""
    head = text[:HEAD_SIZE]
    if SPDX_IDENTIFIER.search(head) or _recognised_text(head) != {"BSD-3-Clause"}:
        return ""
    found = _BEFORE_DISCLAIMER.search(_flat(head))
    further = found[1].strip() if found else ""
    # "Alternatively, ... the GPL" offers another license beside it: no condition on this one.
    return "BSD-3-Clause" if re.search(r"\w", further) and not further.startswith("alternatively") else ""


_COPYRIGHT = policy_tables.load("copyright")
# A comment line opening with "copyright", its "(c)" and years, then the holder (or none: it is on the next line).
_COPYRIGHT_LINE = re.compile(
    r"^[\s/*#;!-]*copyright\b(?:\s*(?:\(c\)|©))?[\s,:]*(?:(?:\d{4}|present)[\s,\u2013-]*)*(?:by\s+)?(.*)$",
    re.IGNORECASE,
)
_MARKS = ("/", "*", "#", ";", "!", "-")
_COMMENT_MARKS = re.compile(r"^[\s/*#;!-]*")
_NOT_NAMES = re.compile(r"<[^>]*>|\([^)]*@[^)]*\)|\bhttps?://\S+|\ball rights reserved\b\.?", re.IGNORECASE)
# How much of a source is read for its copyright lines.
_SOURCE_HEAD = 1024


def copyright_holders(head: str) -> tuple[str, ...]:
    """The copyright holders `head`'s comment lines name (`Copyright (c) 2013-2017, Matt Godbolt`), in order."""
    lines = head.splitlines()
    found: list[str] = []
    for at, line in enumerate(lines):
        if (match := _COPYRIGHT_LINE.match(line)) is None:
            continue
        holder = _holder(match[1]) or _next_holder(lines[at + 1 :])
        if holder and holder.split()[0].lower() not in _COPYRIGHT["not_holders"]:
            found.append(holder)
    return tuple(dict.fromkeys(found))


def _next_holder(lines: list[str]) -> str:
    """The holder a copyright line with none leaves to the next comment line that is not blank, when that line reads
    as names (`_names`): none when it is code or prose (`Licensed under ...`, `Author: Some One`)."""
    for line in lines:
        if holder := _holder(line):
            return holder if line.lstrip().startswith(_MARKS) and _names(holder) else ""
    return ""


def _names(text: str) -> bool:
    """Whether `text` reads as the names of people or organisations (policy/copyright.toml)."""
    words = text.split()
    if re.search(r"\d|\w:", text) or any(word.lower() in _COPYRIGHT["licence_words"] for word in words):
        return False
    return all(word[0].isupper() or word.lower() in _COPYRIGHT["name_connectors"] for word in words)


def _holder(text: str) -> str:
    """`text` without comment marks, addresses and "all rights reserved"."""
    return _NOT_NAMES.sub("", _COMMENT_MARKS.sub("", text)).strip(" \t.,;*/")


def _words(holder: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", holder.lower())) - frozenset(_COPYRIGHT["filler"])


def _licence_author(holder: str) -> bool:
    """Whether `holder` wrote a licence text (`Free Software Foundation, Inc.`): its notice is no project's (#721)."""
    return holder.lower().startswith(tuple(_COPYRIGHT["licence_authors"]))


def other_holders(project: Project, facts: Facts) -> Iterator[OtherHolders]:
    """Each own source whose first lines name only copyright holders the root license files do not (#721); none
    when they name no holder."""
    roots = [fact.origin.path for fact in facts.of(LicenseFile) if "/" not in fact.origin.path]
    named = (name for path in roots for name in copyright_holders(project.read_head(path)))
    own = frozenset().union(*(_words(name) for name in named if not _licence_author(name)))
    if not own:
        return
    for source in facts.of(SourceFile):
        if not source.lines:  # vendored code, or an empty file
            continue
        holders = copyright_holders(project.read_head(source.path, _SOURCE_HEAD))
        if holders and not any(_words(holder) & own for holder in holders):
            yield OtherHolders(origin=source.origin, holders=holders)


# More words than this before a license's text, excluding copyright lines, make a preface; a title or an
# introductory line does not.
_PREFACE_WORDS = 12


def prefaced(text: str) -> bool:
    """Whether the project prefaces the license text with its own (upstream #595)."""
    head = text[:HEAD_SIZE]
    if (found := _opening(head)) is None:
        return False
    start, words, consumed = found[0], 0, 0
    for line in _QUOTED.sub("", head).splitlines():
        flat = _flat(line)
        if not flat:
            continue
        if consumed + len(flat) > start:
            break
        consumed += len(flat) + 1
        words += 0 if _DECLARATION_LINE.match(line) else len(flat.split())
    return words > _PREFACE_WORDS


# CRAN's stub for `License: MIT + file LICENSE`: the year and the holder the MIT text's notice names.
_CRAN_STUB = re.compile(r"\s*YEAR:[^\n]*\n\s*COPYRIGHT HOLDER:[^\n]*\s*", re.IGNORECASE)
# A file this short that mentions licenses points to other license files.
_NOTE_SIZE = 400


def _note(text: str) -> bool:
    """Whether a license file is only a note: CRAN's stub or a short pointer."""
    return _CRAN_STUB.fullmatch(text) is not None or (len(text) < _NOTE_SIZE and "licens" in text.lower())


_GNU_ABBREVIATIONS = {"": "GPL", "lesser": "LGPL", "affero": "AGPL"}


def _gnu(kind: str, version: str) -> str:
    """A GNU license name pattern, full (`GNU General Public License v3`) or short (`GPLv3`)."""
    full = rf"\bGNU\s+{kind + r'\s+' if kind else ''}general\s+public\s+licen[cs]e,?\s+(?:version\s+|v)"
    # Not part of a longer identifier (`GPL-3.0-or-later`).
    return rf"{full}{version}\b|\b{_GNU_ABBREVIATIONS[kind]}[- ]?v?{version}(?![\w.+-])"


# License names in prose: "the Apache 2.0 and MIT licenses".
_NAMES = tuple(
    (spdx, re.compile(name, re.IGNORECASE))
    for spdx, name in (
        ("Apache-2.0", r"\bapache(?:\s+license)?,?\s+(?:version\s+|v)?2(?:\.0)?\b"),
        ("MIT", r"\bMIT\b"),
        ("BSD-2-Clause", r"\b(?:2|two)-clause\s+BSD\b|\bBSD[- ]2[- ]clause\b"),
        ("BSD-3-Clause", r"\b(?:3|three)-clause\s+BSD\b|\bBSD[- ]3[- ]clause\b"),
        ("MPL-2.0", r"\bmozilla\s+public\s+license,?\s+(?:version\s+|v)?2(?:\.0)?\b|\bMPL[- ]2(?:\.0)?\b"),
        ("ISC", r"\bISC\s+licen[cs]e\b"),
        ("LPPL-1.3c", r"\blatex\s+project\s+public\s+licen[cs]e\b|\bLPPL\b"),
        ("GPL-3.0", _gnu("", "3(?:\\.0)?")),
        ("GPL-2.0", _gnu("", "2(?:\\.0)?")),
        ("LGPL-3.0", _gnu("lesser", "3(?:\\.0)?")),
        ("LGPL-2.1", _gnu("lesser", "2\\.1")),
        ("AGPL-3.0", _gnu("affero", "3(?:\\.0)?")),
        ("BSL-1.0", r"\bboost\s+software\s+licen[cs]e\b"),
    )
)


def _named(text: str) -> frozenset[str]:
    """The licenses an unrecognised text names."""
    head = text[:HEAD_SIZE]
    return frozenset(spdx for spdx, name in _NAMES if name.search(head))


# Known license identifiers, as a bare name may be written (`LPPL-1.3c`).
_IDENTIFIERS = frozenset(
    base_identifier(spdx)
    for spdx in itertools.chain.from_iterable(identifiers_in(expression) for expression, _ in KNOWN_LICENSES)
) | frozenset(spdx for spdx, _ in _NAMES)
# Lines beside a license name: SPDX headers and copyright notices.
_DECLARATION_LINE = re.compile(r"\s*(?:SPDX-[\w-]+:|copyright\b|\(c\)|©)", re.IGNORECASE)
# Words around an identifier in a license name (`The MIT License`, `MIT OR ...`).
_NAME_FILLER = frozenset({"the", "license", "licence", "or", "and"})
# A license's name alone is this short at most.
_NAME_SIZE = 80


def declared_only(text: str) -> frozenset[str]:
    """The licenses a file names without their text (upstream #480): SPDX lines, or one name line (`MIT`), plus at
    most copyright lines. Empty if it holds more."""
    lines = [line for line in text[:HEAD_SIZE].splitlines() if line.strip()]
    names = [line for line in lines if not _DECLARATION_LINE.match(line)]
    if not names:
        return frozenset(spdx for expression in SPDX_IDENTIFIER.findall(text) for spdx in identifiers_in(expression))
    return _names_in(names[0]) if len(names) == 1 and len(names[0]) <= _NAME_SIZE else frozenset()


def _names_in(line: str) -> frozenset[str]:
    """The licenses `line` names if it holds nothing but license names (`The MIT License`)."""
    found = set()
    for spdx, name in _NAMES:
        line, count = name.subn(" ", line)
        found |= {spdx} if count else set()
    tokens = [token for token in re.sub(r"[^\w.+-]+", " ", line).split() if token.lower() not in _NAME_FILLER]
    return frozenset(found | set(tokens)) if all(base_identifier(t) in _IDENTIFIERS for t in tokens) else frozenset()


def _read(path: str, text: str) -> Iterator[LicenseFile]:
    file = PurePosixPath(path)
    reuse = file.parent.name == REUSE_DIRECTORY
    if reuse or (LICENSE_FILE.fullmatch(file.name) and file.suffix not in _code_suffixes()):
        declared = declared_only(text)
        base = "" if reuse else based_on(text)
        found = frozenset() if base else recognised(path, text) or declared
        named = frozenset() if found else _named(text)
        yield LicenseFile(
            origin=Origin(path=path),
            licenses=found,
            note=not found and _note(text),
            named=named,
            declaration=bool(declared),
            preface=bool(found) and not declared and prefaced(text),
            based_on=base,
        )


# A Markdown (`[text](LICENSE)`) or HTML (`href="LICENSE"`) link target.
_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)|href=[\"']([^\"']+)")


# A README's license statement ("licensed under the MIT License"); the name runs to the sentence's end, past a
# version's dot (`version 2.1`).
_UNDER = re.compile(
    r"\b(?:licen[cs]ed|distributed|released|modified|available)\b[^.\n]{0,40}?\bunder\s+(?:the\s+)?"
    r"(?:(?:terms|conditions)\s+of\s+(?:the\s+)?)?(?P<name>(?:[^.\n;:()]|\.(?=\d)){2,100})",
    re.IGNORECASE,
)


def _readme_licenses(text: str) -> frozenset[str]:
    """The licenses named in the README's first license statement that names any."""
    for match in _UNDER.finditer(text):
        name = match["name"]
        named = frozenset(spdx for spdx, pattern in _NAMES if pattern.search(name))
        tokens = re.sub(r"[^\w.+-]+", " ", name).split()
        identifiers = frozenset(token for token in tokens[:1] if base_identifier(token) in _IDENTIFIERS)
        if found := named | identifiers:
            return found
    return frozenset()


def _read_links(path: str, text: str) -> Iterator[Fact]:
    """The root README's links to license files, and the license it states."""
    if "/" in path:
        return
    for match in _LINK.finditer(text):
        target = (match[1] or match[2]).removeprefix("./").split("#")[0]
        if "://" not in target and not target.startswith("/") and LICENSE_FILE.fullmatch(PurePosixPath(target).name):
            yield LicenseLink(origin=Origin(path=path), target=target)
    if licenses := _readme_licenses(text):
        yield ReadmeLicense(origin=Origin(path=path), licenses=licenses)


def _code_suffixes() -> frozenset[str]:
    """Source suffixes, so `License.pm` or `license.t` is not read as a license file."""
    from project_validator.ecosystems import registered  # the profiles define the suffixes; they read licenses

    languages = (ecosystem for ecosystem in registered() if ecosystem.kind == "language")
    found = (suffix for ecosystem in languages for suffix in ecosystem.source_suffixes or {})
    return frozenset((*found, *_TEST_SCRIPTS))


# Perl test scripts, which its profile finds by directory, not suffix.
_TEST_SCRIPTS = (".t",)


def _any_case(name: str) -> str:
    return "".join(f"[{letter.upper()}{letter.lower()}]" for letter in name) + "*"


_LICENSE_FILES = (*(_any_case(name) for name in ("licence", "license", "copying", "unlicense")), f"{REUSE_DIRECTORY}/*")
LICENSE_FILES = SettingsReader(name="license files", files=_LICENSE_FILES, read=_read)


def _read_vendored(path: str, text: str) -> Iterator[Fact]:
    for found in _read(path, text):
        if not found.note:
            yield VendoredLicenseFile(origin=found.origin, licenses=found.licenses | found.named)


VENDORED_LICENSE_FILES = SettingsReader(
    name="vendored license files", files=_LICENSE_FILES, read=_read_vendored, vendored=True
)

LICENSE_LINKS = SettingsReader(
    name="README license links and statements", files=(_any_case("readme"),), read=_read_links
)

__all__ = [
    "LICENSE_FILES",
    "LICENSE_LINKS",
    "REUSE_DIRECTORY",
    "VENDORED_LICENSE_FILES",
    "identifiers_in",
    "recognised",
]
