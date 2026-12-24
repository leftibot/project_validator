"""Shell strict mode, read (docs/rules.md section 2): the shells' `compiler-warnings` is strict mode in every script
with a shebang (PowerShell: every `.ps1`): `set -euo pipefail` (bash, zsh, ksh), `set -eu` (sh, dash), shebang flags
counting; `Set-StrictMode -Version Latest` and `$ErrorActionPreference = 'Stop'` (PowerShell). A later `set +e` or
`set +u` undoes it. The core is stopping on the first failure (`-e`; PowerShell: `$ErrorActionPreference`); the rest,
`-u` and pipefail (PowerShell: `Set-StrictMode`), warns when missing (docs/rules.md, section 2)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from project_validator.core import Context
from project_validator.ecosystems.shell import POWERSHELL, SHELL, ZSH
from project_validator.facts import Fact, Origin
from project_validator.facts.roles import role
from project_validator.facts.settings import SettingsReader
from project_validator.facts.structure import PRODUCT_HIDDEN
from project_validator.tools.shell_scripts import shebang

# What each shell needs set: bash and zsh need pipefail too; POSIX sh has none to set.
_NEEDS = {"bash": "euo pipefail", "zsh": "euo pipefail", "ksh": "euo pipefail", "sh": "eu", "dash": "eu"}
_SET = re.compile(r"^[ \t]*set[ \t]+((?:[-+][A-Za-z]+(?:[ \t]+(?:pipefail|errexit|nounset))?[ \t]*)+)", re.M)
# PowerShell's names are case-insensitive, as these patterns are: a change of case changes nothing.
_STRICT_MODE = re.compile(r"^\s*Set-StrictMode\s+-Version\s+(Latest|[3-9])", re.I | re.M)  # pragma: no mutate
# Case-insensitive too.
_STOP = re.compile(r"^\s*\$ErrorActionPreference\s*=\s*['\"]Stop['\"]", re.I | re.M)  # pragma: no mutate


@dataclass(frozen=True, slots=True, kw_only=True)
class StrictMode(Fact):
    """A script with a shebang (or a `.ps1`), its language, and what of strict mode it lacks ("" when strict)."""

    language: str
    lacks: str
    # Whether what it lacks is past the core of strict mode (it stops on the first failure): then it warns.
    rest_only: bool = False


def _posix_lacks(text: str, shell: str, flags: list[str]) -> list[str]:
    """What of strict mode a script run by `shell` lacks, with the shebang's `flags`."""
    needs = _NEEDS[shell]
    on: set[str] = set()
    _set(flags, on)
    for found in _SET.finditer(text):
        _set(found[1].split(), on)
    missing = [f"-{flag}" for flag in ("e", "u") if flag in needs and flag not in on]
    if "pipefail" in needs and "pipefail" not in on:
        missing.append("-o pipefail")
    return missing


def _set(words: list[str], on: set[str]) -> None:
    """Turn the flags in `on` on or off as a `set` command's `words` say."""
    for index, word in enumerate(words):
        following = words[index + 1] if index + 1 < len(words) else ""
        option = {"pipefail": "pipefail", "errexit": "e", "nounset": "u"}.get(following)
        if word.startswith("-"):
            on |= set(word[1:]) - {"o"}
            if "o" in word and option:  # `-o pipefail`, `-euo pipefail`
                on.add(option)
        elif word.startswith("+"):
            on -= set(word[1:]) - {"o"}
            if "o" in word and option:
                on.discard(option)


# What stops each language's script on the first failure: the core of strict mode.
_CORE = {SHELL: "-e", ZSH: "-e", POWERSHELL: "$ErrorActionPreference = 'Stop'"}
_JOINED = {SHELL: " ", ZSH: " ", POWERSHELL: ", "}


def _strict_mode(path: str, language: str, missing: list[str]) -> StrictMode:
    """`path`'s strict mode: what it lacks, and whether that is only past the core."""
    lacks = _JOINED[language].join(missing)
    rest_only = bool(missing) and _CORE[language] not in missing
    return StrictMode(origin=Origin(path=path), language=language, lacks=lacks, rest_only=rest_only)


def _powershell_lacks(text: str) -> list[str]:
    missing = []
    if not _STRICT_MODE.search(text):
        missing.append("Set-StrictMode -Version Latest")
    if not _STOP.search(text):
        missing.append(_CORE[POWERSHELL])
    return missing


def _read(context: Context) -> Iterator[Fact]:
    project = context.project
    # The hidden folders whose files are the project's (`.clusterfuzzlite/build.sh`), as for its sources.
    for path in project.files(hidden=PRODUCT_HIDDEN):
        if role(path) == "vendored":
            continue
        suffix = PurePosixPath(path).suffix.lower()
        if suffix == ".ps1":
            text = project.read_text(path)
            yield _strict_mode(path, POWERSHELL, _powershell_lacks(text))
            continue
        if suffix not in ("", ".sh", ".bash", ".zsh", ".ksh"):
            continue
        head = project.read_head(path, 160)  # pragma: no mutate: any length holding the shebang line
        found = shebang(head)
        if not found or found[0] not in _NEEDS:
            continue
        text = project.read_text(path)
        # The script's language, as its source's: a `.zsh` file, or a suffixless one run by zsh.
        language = ZSH if suffix == ".zsh" or (not suffix and found[0] == "zsh") else SHELL
        yield _strict_mode(path, language, _posix_lacks(text, *found))


STRICT_MODE_READER = SettingsReader(name="shell strict mode", files=(), read_project=_read)


__all__ = ["STRICT_MODE_READER", "StrictMode"]
