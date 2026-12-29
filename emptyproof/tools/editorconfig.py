"""EditorConfig (`.editorconfig`), which several formatters read (dotnet format, shfmt)."""

from __future__ import annotations

from emptyproof.facts.settings import file_reader

EDITORCONFIG = file_reader("EditorConfig", (".editorconfig",))
