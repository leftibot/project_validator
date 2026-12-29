"""Entry point for the browser page (`web/`, upstream #127): validate a folder the visitor picks, under Pyodide.

The page has no token and the folder no `origin`, so the host is never asked; nothing is built.
"""

from __future__ import annotations

import contextlib
import io

from emptyproof.cli import main


def report(path: str, *arguments: str) -> tuple[int, str]:
    """Run `emptyproof PATH --format html *arguments`: the exit code and HTML ("" on usage error)."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
        code = main([path, "--format", "html", *arguments])
    return code, printed.getvalue()


__all__ = ["report"]
