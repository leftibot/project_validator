# Writing a plugin

A plugin is a Python file in a `--plugin-dir DIR`. Every module-level `Check`, `CiProvider`, `Ecosystem` or component
(`Tool`, `SettingsReader`, `CommandExpander`, `Action`, ...) in it is picked up. [The architecture](architecture.md)
says how the parts fit.

## A check or a CI provider

```python
from emptyproof.ci import CiProvider
from emptyproof.core import Context, Result, check

EXAMPLE_CI = CiProvider(name="Example CI", files=("example-ci.yml",))


@check(name="has-readme", description="The project has a README")
def has_readme(context: Context) -> Result:
    if context.project.exists("README.md"):
        return Result.passed("README.md found")
    return Result.failed("no README.md")
```

A detail about one file says so: `Detail("src/a.c:3: a merge-conflict marker", file="src/a.c", line=3)`, or
`Detail.at(text, fact.origin)` for what a fact says.

## Adding an ecosystem

A profile holds everything known about an ecosystem: how it is recognised, its tools, the settings its practices ask
for, and what varies between its CI jobs. Checks are generic: each judges every language some component handles.

A built-in profile is `emptyproof/ecosystems/<name>.py` (or a package), with `tests/layouts/<name>.py`, the
fixtures `tests/fixtures/well_configured_<name>` and `bare_<name>`, and `docs/ecosystems/<name>.md`. `python -m
emptyproof.scaffold <name> <Label> <suffix>...` writes them all.

An ecosystem is a language, or a format (`kind="format"`): files that are not programs, judged for hygiene only, with a
`Parser` (`emptyproof.facts.wellformed`) per format for `data-wellformed`. It is recognised by any of:

- `BuildSystem.files`: names (`build.zig`), patterns (`*.csproj`) or directory patterns ending in `/`;
- `source_suffixes`: suffixes only it uses;
- `source_names`: names of sources with no telling suffix (`Dockerfile`, `Dockerfile.*`);
- `detect`: a probe that reads files and returns the languages or formats found;
- `ambiguous_suffixes`: shared suffixes (`.h`), counted only once recognised another way.

Claiming another ecosystem's build file, suffix or source name is an error. `--map` lists the suffixes no ecosystem
recognises.

```python
from emptyproof.ecosystems.model import BuildSystem, Ecosystem, toolchain_patterns
from emptyproof.facts.axes import versions_axis
from emptyproof.facts.formatting import Enforcement, flagged, format_tool
from emptyproof.facts.tools import defined_by

CRYSTAL = Ecosystem(
    label="Crystal",
    languages=frozenset({"Crystal"}),
    build_systems=(BuildSystem(name="Shards", files=("shard.yml",), languages=frozenset({"Crystal"})),),
    source_suffixes={".cr": "Crystal"},
    # How CI names the toolchain: `crystal: 1.14.0` to crystal-lang/install-crystal, or `crystal spec` without one.
    toolchain=toolchain_patterns(
        "Crystal",
        version=r"(\d+\.\d+(?:\.\d+)?|latest|nightly)",
        inputs=("crystal",),
        programs=(("crystal", "spec"), ("crystal", "build"), ("crystal", "run"), "shards"),
        setup=("crystal",),
    ),
)
# platform-matrix: OS x Crystal version.
CRYSTAL_VERSIONS = versions_axis("Crystal version", "Crystal", frozenset({"Crystal"}))
# code-formatting: the formatter has fixed rules; `crystal tool format --check` fails on unformatted files, without
# `--check` it rewrites them.
CRYSTAL_FORMAT = format_tool(
    name="crystal tool format",
    languages=frozenset({"Crystal"}),
    can={Enforcement.CHECK: "crystal tool format --check", Enforcement.APPLY: "crystal tool format"},
    formats=flagged(("crystal", "tool", "format"), checks=("--check",)),
    style=defined_by(),
)
```

`--list --format json` shows which ecosystems each check applies to, plugins' included.
