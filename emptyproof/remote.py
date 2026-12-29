"""Other repositories' reusable workflows and actions that CI names, read from a local cache (plan #552, 2026-12-07).

The validator judges the project's own definition, including the CI code it names by reference; never the state of
the host or of outside services. Judging reads only the cache (`$XDG_CACHE_HOME/emptyproof/remote`); only
`--fetch` uses the network, to fetch from GitHub what is missing, and again what a tag or branch names, which can
move. A remote file is named `remote:<ref>/<owner>/<repo>/<path>` (`reference`), so a path below it (an action's
`action.yml`) is still a path.
"""

from __future__ import annotations

import os
import re
import urllib.error
import urllib.request
from pathlib import Path

PREFIX = "remote:"
_RAW = "https://raw.githubusercontent.com/"
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SEGMENT = re.compile(r"^[\w.-]+$")
# Fetch timeout, in seconds.
TIMEOUT = 20


def reference(repository: str, path: str, ref: str) -> str:
    """The name of file `path` of `repository` (`owner/repo`) at `ref`."""
    return f"{PREFIX}{ref}/{repository}/{path}".rstrip("/")


def is_remote(path: str) -> bool:
    return path.startswith(PREFIX)


def pinned(name: str) -> bool:
    """Whether remote file `name` is at a full commit, which cannot move."""
    return bool(_COMMIT.fullmatch(name.removeprefix(PREFIX).partition("/")[0]))


def shown(name: str) -> str:
    """`owner/repo/path@ref`, as a workflow writes remote file `name`."""
    ref, _, rest = name.removeprefix(PREFIX).partition("/")
    return f"{rest}@{ref}"


def beside(name: str, path: str) -> str:
    """The file `path` of the repository and ref remote file `name` is in: what `./path` means there."""
    ref, _, rest = name.removeprefix(PREFIX).partition("/")
    owner, name_, _ = rest.split("/", 2)
    return reference(f"{owner}/{name_}", path, ref)


def _cache() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base, "emptyproof", "remote")


def _get(url: str) -> str | None:
    """The text at `url`; None when there is none (404) or it cannot be fetched."""
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as response:  # noqa: S310 - a fixed https origin
            return str(response.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def read(name: str, *, fetch: bool = False) -> str | None:
    """The text of remote file `name`: from the cache, or with `fetch` from GitHub when missing or able to move (and
    then cached); None if malformed, missing, or not cached without `fetch`."""
    ref, _, rest = name.removeprefix(PREFIX).partition("/")
    parts = rest.split("/")
    if len(parts) < 3 or not all(_SEGMENT.match(part) for part in (ref, *parts)) or ".." in parts:
        return None
    cached = _cache().joinpath(ref, *parts)
    if cached.is_file() and not (fetch and not pinned(name)):
        return cached.read_text(encoding="utf-8")
    if not fetch:
        return None
    text = _get(f"{_RAW}{'/'.join(parts[:2])}/{ref}/{'/'.join(parts[2:])}")
    if text is not None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text(text, encoding="utf-8")
    return text


__all__ = ["PREFIX", "beside", "is_remote", "pinned", "read", "reference", "shown"]
