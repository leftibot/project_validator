#!/usr/bin/env python3
"""Fuzz target: the shell and PowerShell script splitters never raise."""

from __future__ import annotations

import sys

import atheris

with atheris.instrument_imports():
    from emptyproof.facts.shell import POWERSHELL, split_script


def TestOneInput(data: bytes) -> None:
    text = data.decode("utf-8", "surrogateescape")
    list(split_script(text))
    list(split_script(text, dialect=POWERSHELL))


if __name__ == "__main__":
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()
