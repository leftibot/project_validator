"""just: the recipes `just [recipe ...]` runs, dependencies first (upstream #208)."""

from __future__ import annotations

import unittest

from project_validator.build_systems.just import Recipe, _body
from project_validator.facts import Command, Origin, Unknown
from project_validator.facts.expansion import Script
from tests.support import github_job, project_facts

# A cut-down real justfile: a variable, a dependency, default and variadic parameters, a continued body, quiet prefix.
JUSTFILE = """\
# The default recipe is the first.
gallery_dir := "./gallery"
export MODE := 'release'

build:
  cd core; \\
  cargo build --release
  @cp core/out.wasm out.wasm

test *filter: build
  tt run {{filter}}

install target="@local": build
  ./scripts/package "{{target}}"

[private]
gallery: build
  typst c "{{gallery_dir}}/a.typ"

lint:
    -typos
    stylua --check {{ gallery_dir }}
"""


def _run(line: str, files: dict[str, str] | None = None) -> tuple[list[tuple[str, ...]], list[str]]:
    """What `line` runs through the justfile (each command's words), and the subjects of what is unknown."""
    facts = project_facts({"justfile": JUSTFILE, **(files or {}), **github_job("ubuntu-latest", line)})
    commands = [command.argv for command in facts.of(Command) if command.via]
    return commands, [unknown.subject for unknown in facts.of(Unknown)]


BUILD = [("cd", "core"), ("cargo", "build", "--release"), ("cp", "core/out.wasm", "out.wasm")]


class JustTests(unittest.TestCase):
    def test_a_recipe_runs_after_its_dependencies(self) -> None:
        self.assertEqual(_run("just test"), ([*BUILD, ("tt", "run")], []))

    def test_just_named_by_its_path_runs_the_recipe(self) -> None:
        self.assertEqual(_run("/usr/local/bin/just test"), ([*BUILD, ("tt", "run")], []))

    def test_arguments_fill_the_parameters(self) -> None:
        self.assertEqual(_run("just test shapes"), ([*BUILD, ("tt", "run", "shapes")], []))
        self.assertEqual(_run("just install"), ([*BUILD, ("./scripts/package", "@local")], []))
        self.assertEqual(_run("just install @preview")[0][-1], ("./scripts/package", "@preview"))

    def test_variables_are_interpolated_and_line_prefixes_dropped(self) -> None:
        self.assertEqual(_run("just lint"), ([("typos",), ("stylua", "--check", "./gallery")], []))
        self.assertEqual(_run("just gallery")[0][-1], ("typst", "c", "./gallery/a.typ"))
        self.assertEqual(_run("just gallery_dir=docs gallery")[0][-1], ("typst", "c", "docs/a.typ"))

    def test_several_recipes_run_in_turn_each_once(self) -> None:
        commands, _ = _run("just lint build test")
        self.assertEqual(commands, [("typos",), ("stylua", "--check", "./gallery"), *BUILD, ("tt", "run")])

    def test_without_a_recipe_just_runs_the_first(self) -> None:
        self.assertEqual(_run("just"), (BUILD, []))

    def test_the_justfile_is_found_where_just_runs_or_named(self) -> None:
        moved = {"justfile": "", "docs/Justfile": "html:\n  mdbook build\n"}
        self.assertEqual(_run("cd docs && just html", moved), ([("mdbook", "build")], []))
        named = {"ci.just": "check:\n  ruff check .\n"}
        self.assertEqual(_run("just --justfile ci.just check", named), ([("ruff", "check", ".")], []))

    def test_listing_runs_nothing(self) -> None:
        self.assertEqual(_run("just --list"), ([], []))

    def test_what_cannot_be_read_is_unknown(self) -> None:
        self.assertEqual(_run("just deploy"), ([], ["the just recipe deploy"]))
        shebang = {"justfile": "bench:\n  #!/usr/bin/env python3\n  print(1)\n"}
        self.assertEqual(_run("just bench", shebang), ([], ["the just recipe bench"]))
        computed = {"justfile": 'tool := env_var("TOOL")\ncheck:\n  {{tool}} check\n'}
        self.assertEqual(_run("just check", computed)[1], ["the just recipe check"])

    def test_a_shell_shebang_recipe_is_a_script(self) -> None:
        shebang = {"justfile": "check:\n  #!/usr/bin/env bash\n  set -euo pipefail\n  ruff check .\n"}
        self.assertEqual(_run("just check", shebang)[0][-1], ("ruff", "check", "."))

    def test_the_justfile_is_found_above_where_just_runs(self) -> None:
        nested = {"justfile": "check:\n  ruff check .\n", "docs/guide.md": ""}
        self.assertEqual(_run("cd docs && just check", nested), ([("ruff", "check", ".")], []))

    def test_the_nearest_justfile_up_from_where_just_runs_is_read(self) -> None:
        nested = {
            "a/justfile": "check:\n  ruff check a\n",
            "a/b/justfile": "check:\n  ruff check b\n",
            "a/b/c/d/x.md": "",
        }
        self.assertEqual(_run("cd a/b/c/d && just check", nested), ([("ruff", "check", "b")], []))
        self.assertEqual(_run("cd a && just check", nested), ([("ruff", "check", "a")], []))

    def test_a_justfile_named_is_read_from_where_just_runs(self) -> None:
        named = {"tools/build.just": "check:\n  ruff check tools\n"}
        for line in ("cd tools && just -f build.just check", "cd tools && just --justfile build.just check"):
            with self.subTest(line=line):
                self.assertEqual(_run(line, named), ([("ruff", "check", "tools")], []))

    def test_without_a_justfile_what_just_runs_is_unknown(self) -> None:
        facts = project_facts(github_job("ubuntu-latest", "just test"))
        found = [(unknown.subject, unknown.reason) for unknown in facts.of(Unknown)]
        self.assertEqual(found, [("the justfile", "none is found where just runs")])

    def test_an_override_s_value_may_hold_an_equals_sign(self) -> None:
        self.assertEqual(_run("just gallery_dir=a=b gallery")[0][-1], ("typst", "c", "a=b/a.typ"))

    def test_set_overrides_a_variable(self) -> None:
        self.assertEqual(_run("just --set gallery_dir docs gallery")[0][-1], ("typst", "c", "docs/a.typ"))

    def test_an_undefined_dependency_and_unread_lines_are_skipped(self) -> None:
        odd = {"justfile": "x = y\ncheck: missing\n  ruff check .\n"}
        self.assertEqual(_run("just check", odd), ([("ruff", "check", ".")], []))

    def test_just_run_outside_the_project_is_not_followed(self) -> None:
        """Nor is just told to work outside it (#957)."""
        for line in ("cd /tmp && just test", "just -d /tmp/x test", "just --working-directory ../x test"):
            with self.subTest(line=line):
                self.assertEqual(_run(line), ([], []))

    def test_just_told_to_work_in_a_folder_of_the_project_reads_its_justfile(self) -> None:
        nested = {"tools/justfile": "check:\n  ruff check .\n"}
        self.assertEqual(_run("just -d tools check", nested), ([("ruff", "check", ".")], []))

    def test_options_are_read_with_or_without_an_equals_sign_and_an_override_may_follow_the_recipe(self) -> None:
        named = {"ci.just": "check:\n  ruff check .\n"}
        self.assertEqual(_run("just --justfile=ci.just check", named), ([("ruff", "check", ".")], []))
        self.assertEqual(_run("just --yes lint"), ([("typos",), ("stylua", "--check", "./gallery")], []))
        self.assertEqual(_run("just gallery --set gallery_dir docs")[0][-1], ("typst", "c", "docs/a.typ"))

    def test_an_option_missing_its_value_takes_none(self) -> None:
        """`-d` with no folder works where just runs; `--set` with no variable sets none, leaving `=` as a recipe."""
        self.assertEqual(_run("just -d"), (BUILD, []))
        self.assertEqual(_run("just check -f"), ([], ["the just recipe check"]))
        self.assertEqual(
            _run("just lint --set"), ([("typos",), ("stylua", "--check", "./gallery")], ["the just recipe ="])
        )


class RecipeBodyTests(unittest.TestCase):
    """What a recipe's body runs, each line placed by its line number."""

    def test_a_shell_shebang_is_skipped_and_a_dash_ignores_the_line_s_failure(self) -> None:
        recipe = Recipe(line=1, body=[(2, "#!/bin/bash"), (3, "echo a-b"), (4, "-@Xvfb :1")])
        ignored = "just ignores its failure (-)"
        self.assertEqual(
            list(_body(recipe, "r", "justfile", {})),
            [
                Script(text="echo a-b", origin=Origin(path="justfile", at=("r", 3))),
                Script(text="Xvfb :1", origin=Origin(path="justfile", at=("r", 4)), advisory=ignored),
            ],
        )

    def test_another_language_s_body_is_unknown(self) -> None:
        recipe = Recipe(line=1, body=[(2, "#!/usr/bin/env python3"), (3, "print(1)")])
        reason = "its body is a /usr/bin/env python3 script"
        unknown = Unknown(origin=Origin(path="justfile", at=("r",)), subject="the just recipe r", reason=reason)
        self.assertEqual(list(_body(recipe, "r", "justfile", {})), [unknown])

    def test_a_value_computed_when_just_runs_leaves_the_rest_unknown(self) -> None:
        recipe = Recipe(line=1, body=[(2, "echo {{x}}"), (3, "ls")])
        reason = "'echo {{x}}' interpolates a value computed when just runs"
        unknown = Unknown(origin=Origin(path="justfile", at=("r", 2)), subject="the just recipe r", reason=reason)
        self.assertEqual(list(_body(recipe, "r", "justfile", {"x": None})), [unknown])
