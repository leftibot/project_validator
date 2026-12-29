"""Lua and Luau: LuaRocks packaging, the Lua versions CI runs, and its tools (busted, luacov, StyLua, luacheck, ...)."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

from emptyproof.ecosystems.model import BuildSystem, Ecosystem, toolchain_patterns
from emptyproof.facts import Command, Facts, Setting, resolved
from emptyproof.facts.analysis import Strictness, analysed, analyzer, type_checked, type_checker
from emptyproof.facts.arguments import has_option, starts_with
from emptyproof.facts.axes import versions_axis
from emptyproof.facts.coverage import Granularity, coverage_tool, reported
from emptyproof.facts.expansion import Action
from emptyproof.facts.formatting import Enforcement, flagged, format_tool
from emptyproof.facts.outputs import BuildOutput, directories, ignored_at_top_level
from emptyproof.facts.practices import Practice, PracticeName, Wording, always, required
from emptyproof.facts.settings import SettingsReader, file_reader, json_settings, matched_settings
from emptyproof.facts.shell import split_words
from emptyproof.facts.testing import TestFiles, test_runner, tested, tests_of
from emptyproof.facts.tools import Run, defined_by, either, setting_off, starts, unless_off, when
from emptyproof.text import pattern
from emptyproof.tools.limits import function_length_limiters
from emptyproof.tools.scanners import multi_language_scanners

LUA = frozenset({"Lua"})

# A rockspec names the package; `rockspecs/` holds past versions'.
LUAROCKS = BuildSystem(name="LuaRocks", files=("*.rockspec",), languages=LUA)


# --- Tests and coverage -------------------------------------------------------------------------------------------

# busted looks for `_spec` files under spec/; Neovim plugins keep plenary's busted specs under tests/.
BUSTED_SPECS = TestFiles(
    name="busted specs (spec/**/*_spec.lua)",
    languages=LUA,
    path=re.compile(r"(?:^|/)(?:spec|tests?)/.+_spec\.lua$"),
    contains=re.compile(r"\b(?:describe|it)\s*\("),
)


def _plenary(command: Command) -> bool:
    """`nvim --headless -c "PlenaryBustedDirectory tests"`: plenary.nvim's busted, inside Neovim."""
    argv = resolved(command)
    return argv[:1] == ("nvim",) and any("PlenaryBusted" in word for word in argv)


def _runs_busted(command: Command) -> bool:
    return starts(("busted",), ("luarocks", "test"))(command) or _plenary(command)


BUSTED = test_runner(
    name="busted",
    languages=LUA,
    how="busted (or luarocks test)",
    runs=lambda command, _facts: tested() if _runs_busted(command) else None,
    tests=tests_of(BUSTED_SPECS.name),
)

# `.busted` is Lua: `return { default = { coverage = true } }` turns luacov on for every run.
_BUSTED_COVERAGE = re.compile(r"\bcoverage\s*=\s*(true)\b")


def _read_busted(path: str, text: str) -> Iterator[Setting]:
    return matched_settings("busted", path, text, {"coverage": (_BUSTED_COVERAGE, True)})


BUSTED_SETTINGS = SettingsReader(name="busted", files=(".busted",), read=_read_busted)


def _luacov(command: Command, facts: Facts) -> Run | None:
    """luacov (line coverage): `busted --coverage`, `coverage = true` in `.busted`, or `luacov` itself."""
    argv = resolved(command)
    if starts_with(argv, ("luacov",)) is not None:
        return reported(Granularity.LINE)
    if not _runs_busted(command):
        return None
    # Under Plenary, `-c` is nvim's `-c <command>`, not busted's coverage flag.
    if not _plenary(command) and has_option(argv, "--coverage", "-c"):
        return reported(Granularity.LINE)
    configured = facts.where(Setting, tool="busted", key="coverage")
    return reported(Granularity.LINE, read=configured) if configured else None


LUACOV = coverage_tool(
    name="luacov",
    languages=LUA,
    can={Granularity.LINE: "busted --coverage (luacov)"},
    measures=_luacov,
    reads=("busted",),
)


# --- Formatting ---------------------------------------------------------------------------------------------------

STYLUA_SETTINGS = file_reader("StyLua", ("stylua.toml", ".stylua.toml"))

# StyLua's settings file is optional. Its pre-commit hooks are `stylua` (rewrites) and `stylua-check`.
STYLUA = format_tool(
    name="StyLua",
    languages=LUA,
    can={Enforcement.CHECK: "stylua --check .", Enforcement.APPLY: "stylua ."},
    formats=either(flagged(("stylua",), checks=("--check", "-c")), flagged(("stylua-check",), checks=())),
    style=defined_by(files=(STYLUA_SETTINGS.name,)),
)
STYLUA_ACTION = Action(
    name="JohnnyMorganz/stylua-action", runs=lambda inputs: (("stylua", *split_words(inputs.get("args", ""))),)
)


# --- Warnings, analysis and type checking ----------------------------------------------------------------------------

# Lua has no compiler warnings; linters stand in. luacheck fails on any warning, so running it counts as strict
# warnings treated as errors.
LUACHECK = pattern("luacheck", r"\bluacheck\b")
SELENE = pattern("selene", r"\bselene\b")

WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=LUA,
    requirements=always(required(LUACHECK, in_files=False), required(SELENE, in_files=False)),
    any_one=True,
    words=Wording(kind="Lua linters", hint="run luacheck (with a .luacheckrc) or selene (with a selene.toml) in CI"),
)

LUACHECK_SETTINGS = file_reader("luacheck", (".luacheckrc",))
SELENE_SETTINGS = file_reader("selene", ("selene.toml",))

LUACHECK_ANALYZER = analyzer(
    name="luacheck",
    languages=LUA,
    how="luacheck .",
    analyses=when(starts(("luacheck",)), analysed),
    rules=defined_by(files=(LUACHECK_SETTINGS.name,)),
)
# selene needs a `selene.toml` naming its standard library (`std = "lua54"`).
SELENE_ANALYZER = analyzer(
    name="selene",
    languages=LUA,
    how="selene .",
    analyses=when(starts(("selene",)), analysed),
    rules=defined_by(files=(SELENE_SETTINGS.name,), default=False),
)
LUACHECK_ACTION = Action(
    name="lunarmodules/luacheck", runs=lambda inputs: (("luacheck", *split_words(inputs.get("args", "."))),)
)

LUALS_SETTINGS = SettingsReader(
    name="lua-language-server",
    files=(".luarc.json", ".luarc.jsonc"),
    read=lambda path, text: json_settings("lua-language-server", path, text, comments=True),
)

# The Lua language server checks LuaCATS annotations (`---@param`); luau-analyze checks Luau's own types.
LUALS = type_checker(
    name="lua-language-server",
    languages=LUA,
    can={Strictness.CHECKS: "lua-language-server --check . (with LuaCATS annotations)"},
    # `"diagnostics.enable": false` turns every diagnostic off (upstream #477).
    checks=unless_off(
        when(starts(("lua-language-server",)), lambda: type_checked(strict=False)),
        setting_off("lua-language-server", "diagnostics.enable", False),
    ),
    configuration=defined_by(files=(LUALS_SETTINGS.name,)),
)
# EmmyLua's checker reads the same annotations, configured in `.emmyrc.json`.
EMMYLUA_SETTINGS = file_reader("emmylua_check", (".emmyrc.json",))
EMMYLUA_CHECK = type_checker(
    name="emmylua_check",
    languages=LUA,
    can={Strictness.CHECKS: "emmylua_check . (with LuaCATS annotations)"},
    checks=when(starts(("emmylua_check",)), lambda: type_checked(strict=False)),
    configuration=defined_by(files=(EMMYLUA_SETTINGS.name,)),
)
LUAU_ANALYZE = type_checker(
    name="luau-analyze",
    languages=LUA,
    can={Strictness.CHECKS: "luau-analyze ."},
    checks=when(starts(("luau-analyze",)), lambda: type_checked(strict=False)),
)


# Teal (Lua with types): `tl check`, or `tl gen --check`, which also writes the Lua.
def _teal_checks(command: Command) -> bool:
    argv = resolved(command)
    return bool(starts_with(argv, ("tl", "check"))) or (bool(starts_with(argv, ("tl", "gen"))) and "--check" in argv)


TEAL = type_checker(
    name="tl",
    languages=LUA,
    can={Strictness.CHECKS: "tl check <file.tl> (Teal)"},
    checks=lambda command, _facts: type_checked(strict=False) if _teal_checks(command) else None,
)

# semgrep reads Lua; CodeQL and GitLab SAST do not.
SECURITY_SCANNERS = multi_language_scanners(LUA)

FUNCTION_LENGTH_LIMITERS = function_length_limiters(LUA)


# --- Outputs -------------------------------------------------------------------------------------------------------

ROCKS_TREE = BuildOutput(
    languages=LUA,
    name="the local rocks tree",
    build_systems=frozenset({LUAROCKS.name}),
    globs=ignored_at_top_level(r"lua_modules|\.luarocks"),
    paths=(*directories("lua_modules"), *directories(".luarocks")),
    hint="consider ignoring lua_modules/ and .luarocks/ (luarocks init writes them)",
    artifacts=("lua_modules/", ".luarocks/"),
)
LUACOV_OUTPUT = BuildOutput(
    languages=LUA,
    name="luacov's output",
    globs=ignored_at_top_level(r"luacov\.\*\.out|luacov\.(?:stats|report)\.out|\*\.out"),
    paths=("luacov.stats.out", "luacov.report.out"),
    hint="consider ignoring luacov.*.out",
    artifacts=("luacov.stats.out", "luacov.report.out"),
)


# --- Recognition and toolchains -----------------------------------------------------------------------------------

# leafo/gh-actions-lua's `luaVersion`: `5.4`, `5.1.5`, `luajit-2.1`, `luajit-openresty`.
_LUA_VERSION = r"(5\.\d(?:\.\d)?|luajit(?:-[\w.-]+)?)"


def _setup_neovim(inputs: Mapping[str, str]) -> str | None:
    """rhysd/action-setup-vim with `neovim: true`: the Neovim `version` (default stable). Plain Vim runs no Lua."""
    if str(inputs.get("neovim", "")).lower() != "true":
        return None
    version = inputs.get("version", "")
    return f"Neovim {version if version and '${{' not in version else 'stable'}"


LUA_ECOSYSTEM = Ecosystem(
    label="Lua",
    links={"Lua": "https://www.lua.org/"},
    languages=LUA,
    build_systems=(LUAROCKS,),
    # Teal's `.tl` sources are Lua with types.
    source_suffixes={".lua": "Lua", ".luau": "Lua", ".tl": "Lua"},
    toolchain=toolchain_patterns(
        "Lua",
        version=_LUA_VERSION,
        inputs=("luaVersion", "lua-version"),
        images=("nickblah/lua",),
        # Tools that run on a Lua interpreter (StyLua, selene and the language server are standalone binaries).
        programs=("lua", "busted", "luarocks", "luacheck", "luacov"),
        actions=("gh-actions-lua",),
        steps=(("rhysd/action-setup-vim", _setup_neovim),),
    ),
    ci_programs=(("stylua",), ("selene",), ("lua-language-server",), ("luau-analyze",), ("tl", "check")),
)

LUA_VERSIONS = versions_axis("Lua version", "Lua", LUA)
