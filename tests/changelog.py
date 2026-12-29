"""Changelog fragments (upstream #540): each change adds one bullet as a file in `changelog.d/`.

The release assembles them into CHANGELOG.md, so open pull requests never edit the same lines.

    python -m tests.changelog assemble 0.2.0
    python -m tests.changelog check origin/main

`assemble` appends the bullets, by file name, to the version's section (creating it) and deletes the fragments; a
fragment that is not one bullet changes nothing. `check` (CI, on a pull request) fails when the branch changes
`emptyproof/` without adding a fragment, or when the diff cannot be computed.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path, PurePath, PurePosixPath

from tests.changed_mutants import git
from tests.release_check import section

ROOT = Path(__file__).resolve().parent.parent
FOLDER = "changelog.d"
PACKAGE = "emptyproof/"


class FragmentError(ValueError):
    """A fragment that is not one Markdown bullet."""


def fragments(folder: Path) -> list[Path]:
    """The fragments in `folder`, by file name: its Markdown files but the README."""
    return sorted(path for path in folder.glob("*.md") if _is_fragment(Path(FOLDER, path.name)))


def bullet(path: Path) -> str:
    """The one bullet `path` holds: `- ` then any further lines indented by two spaces, with no blank line."""
    text = path.read_text(encoding="utf-8").strip()
    first, *rest = text.split("\n")
    if not first.startswith("- ") or not all(line.startswith("  ") for line in rest):
        raise FragmentError(
            f"{FOLDER}/{path.name} is not one bullet: a fragment is one Markdown bullet (`- ` then its further lines "
            f"indented by two spaces, with no blank line), as in CHANGELOG.md"
        )
    return text


def assemble(changelog: str, version: str, bullets: list[str]) -> str:
    """`changelog` with `bullets` at the end of the version's section, or in a new section above the newest release."""
    if not bullets:
        return changelog
    found = section(changelog, version)
    if found is None:
        return _new_section(changelog, version, bullets)
    body = found[1].strip()
    after_list = body.rsplit("\n\n", 1)[-1].startswith("- ")
    return _insert(changelog, found.end(1), "\n" if after_list else "\n\n", "\n".join(bullets))


def _new_section(changelog: str, version: str, bullets: list[str]) -> str:
    last = re.search(r"^## ", changelog, re.MULTILINE)
    at = last.start() if last else len(changelog)
    return _insert(changelog, at, "\n\n", f"## {version}\n\n" + "\n".join(bullets))


def _insert(changelog: str, at: int, separator: str, block: str) -> str:
    """`changelog` with `separator` and `block` inserted at `at`, trimming blank lines before and keeping one after."""
    rest = changelog[at:]
    return changelog[:at].rstrip("\n") + separator + block + "\n" + ("\n" + rest if rest else "")


def _assemble_command(version: str) -> int:
    paths = fragments(ROOT / FOLDER)
    try:
        bullets = [bullet(path) for path in paths]
    except FragmentError as error:
        print(f"changelog: {error}", file=sys.stderr)
        return 1
    changelog = ROOT / "CHANGELOG.md"
    changelog.write_text(
        assemble(changelog.read_text(encoding="utf-8"), version, bullets), encoding="utf-8", newline="\n"
    )
    for path in paths:
        path.unlink()
    return 0


def missing_fragment(name_status: str) -> str | None:
    """Why a diff (`git diff --name-status`) lacks a needed fragment; None when it does not."""
    changed: list[str] = []
    added: list[str] = []
    for line in name_status.splitlines():
        status, *paths = line.split("\t")
        changed += paths
        if status[0] in "ARC":
            added.append(paths[-1])
    if not any(path.startswith(PACKAGE) for path in changed):
        return None
    if any(_is_fragment(PurePosixPath(path)) for path in added):
        return None
    return f"this branch changes {PACKAGE} but adds no fragment to {FOLDER}/: add one (see {FOLDER}/README.md)"


def _is_fragment(path: PurePath) -> bool:
    return path.parent.as_posix() == FOLDER and path.suffix == ".md" and path.name != "README.md"


def _check_command(base: str) -> int:
    try:
        diff = git("diff", "--name-status", "--no-renames", f"{base}...HEAD", root=ROOT)
    except subprocess.CalledProcessError as error:
        print(f"changelog: cannot compare this branch with {base}: {error.stderr.strip()}", file=sys.stderr)
        return 1
    problem = missing_fragment(diff)
    if problem:
        print(f"changelog: {problem}", file=sys.stderr)
    return 1 if problem else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Assemble or check the changelog fragments of changelog.d/.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("assemble", help="add the fragments to the version's section and delete them").add_argument(
        "version"
    )
    commands.add_parser("check", help="fail when the branch changes the package without a fragment").add_argument(
        "base"
    )
    arguments = parser.parse_args(argv)
    if arguments.command == "assemble":
        return _assemble_command(arguments.version)
    return _check_command(arguments.base)


if __name__ == "__main__":
    sys.exit(main())
