"""Release checks before the build (upstream #337): the tag is `v<version>` of the package's version, CHANGELOG.md
has its section, and changelog.d/ holds no fragment (upstream #540). `--notes FILE` writes that section.

    python tests/release_check.py v0.1.0 --notes notes.md
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def section(changelog: str, version: str) -> re.Match[str] | None:
    """The changelog's `## <version>` section, up to the next `## `; group 1 is its body."""
    return re.search(rf"^## {re.escape(version)}[ \t]*\n(.*?)(?=^## |\Z)", changelog, re.MULTILINE | re.DOTALL)


def notes(changelog: str, version: str) -> str:
    """The body of the changelog's section for `version`, or ""."""
    found = section(changelog, version)
    return found[1].strip() if found else ""


def problems(tag: str, version: str, changelog: str, fragments: Sequence[str] = ()) -> list[str]:
    """Why `tag` cannot be released at `version`, given the changelog and unassembled `fragments` (upstream #540)."""
    if not tag.startswith("v"):
        return [f"the tag {tag} is not v<version>"]
    if tag[1:] != version:
        return [f"the tag {tag} is not the package's version, {version}"]
    if fragments:
        return [
            f"changelog.d holds fragments not yet in CHANGELOG.md ({', '.join(fragments)}): run python -m "
            f"tests.changelog assemble {version}"
        ]
    return [] if notes(changelog, version) else [f"CHANGELOG.md has no section for {version}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that a tag can be released, and write its notes.")
    parser.add_argument("tag")
    parser.add_argument("--notes", type=Path, help="write the release's notes here")
    arguments = parser.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    from emptyproof import __version__  # the checkout's, not an installed copy
    from tests.changelog import fragments

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    left = [path.name for path in fragments(ROOT / "changelog.d")]
    found = problems(arguments.tag, __version__, changelog, left)
    for problem in found:
        print(f"release_check: {problem}", file=sys.stderr)
    if not found and arguments.notes is not None:
        arguments.notes.write_text(notes(changelog, __version__) + "\n", encoding="utf-8")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
