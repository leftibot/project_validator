"""Which settings file a run of a one-file tool reads (#755): tsc's project file, and the ones that file extends."""

from __future__ import annotations

import typing
import unittest

from project_validator.checks.type_checking import type_checking
from project_validator.core import Result, Status
from tests.support import github_job, make_context, temp_project

STRICT = '"compilerOptions": {"strict": true}'
PARTS = {
    "package.json": '{"name": "app", "main": "app.ts"}',
    "app.ts": "export const a = 1;\n" * 10,
    "lib/a.ts": "export const b = 1;\n" * 30,
    "static/b.ts": "export const c = 1;\n" * 20,
    "tsconfig.backend.json": f'{{{STRICT}, "include": ["**/*.ts"], "exclude": ["static"]}}',
}
PYTHON = {
    "pyproject.toml": "[project]\nname = 'app'\n",
    "app/__init__.py": "x = 1\n" * 30,
    "plugins/extra.py": "x = 1\n" * 10,
}
ROOTED = "${configDir}"
NOTHING = "tsc runs in CI but checks nothing (its settings leave it no file to check: {})"


def _checked(files: dict[str, str], *steps: str, parts: dict[str, str] = PARTS) -> Result:
    with temp_project({**parts, **files, **github_job("ubuntu-latest", *steps)}) as root:
        return type_checking.run(make_context(root))


def _unreached(files: dict[str, str], *steps: str, parts: dict[str, str] = PARTS) -> set[str]:
    """The files and folders the result says no run reaches."""
    details = _checked(files, *steps, parts=parts).details
    return {detail.split()[3] for detail in details if detail.startswith("no run reaches ")}


class NamedTests(unittest.TestCase):
    def test_a_run_reads_only_the_project_file_it_names(self) -> None:
        """compiler-explorer: one project file per part, all at the root, each with its own `include` and `exclude`."""
        frontend = {"tsconfig.frontend.json": '{"include": ["static/**/*.ts"]}'}
        for option in ("-p", "--project", "-b", "--build"):
            with self.subTest(option=option):
                step = f"npx tsc {option} ./tsconfig.frontend.json --noEmit"
                self.assertEqual(_unreached(frontend, step), {"app.ts", "lib/"})
        self.assertEqual(_unreached(frontend, "npx tsc -p tsconfig.backend.json --noEmit"), {"static/"})

    def test_runs_of_several_project_files_reach_what_each_of_them_does(self) -> None:
        frontend = {"tsconfig.frontend.json": f'{{{STRICT}, "exclude": ["app.ts", "lib"]}}'}
        named = "npx tsc -p ./tsconfig.{}.json --noEmit"
        both = _checked(frontend, named.format("backend"), named.format("frontend"))
        self.assertEqual((both.status, both.share), (Status.PASS, 1.0), both)

    def test_an_unnamed_run_reads_tsconfig_json_alone(self) -> None:
        files = {"tsconfig.json": '{"include": ["lib"]}', "tsconfig.frontend.json": '{"include": ["static"]}'}
        self.assertEqual(_unreached(files, "npx tsc --noEmit"), {"app.ts", "static/"})

    def test_a_folder_names_its_tsconfig_json(self) -> None:
        files = {"static/tsconfig.json": '{"include": ["."]}', "static/tsconfig.extra.json": '{"exclude": ["b.ts"]}'}
        self.assertEqual(_unreached(files, "npx tsc -p static --noEmit"), {"app.ts", "lib/"})

    def test_a_run_below_a_tsconfig_json_reads_the_nearest_above_it(self) -> None:
        files = {"tsconfig.json": '{"exclude": ["lib/a.ts"]}', "lib/tsconfig.build.json": '{"include": ["a.ts"]}'}
        result = _checked(files, "cd lib && npx tsc --noEmit")
        self.assertIn(NOTHING.format("tsconfig.json exclude: lib/a.ts"), result.details)

    def test_a_named_file_that_is_not_read_takes_no_other_file_s_settings(self) -> None:
        self.assertEqual(_unreached({}, "npx tsc -p configs/build.json --noEmit"), set())
        # Nor one of its name in a folder above: only `tsconfig.json` is looked for there.
        above = {"tsconfig.build.json": '{"exclude": ["lib"]}'}
        self.assertEqual(_checked(above, "cd lib && npx tsc -p tsconfig.build.json").status, Status.PASS)

    def test_what_leaves_a_run_nothing_is_what_its_own_project_file_sets(self) -> None:
        result = _checked({"tsconfig.frontend.json": '{"include": ["gone"]}'}, "npx tsc -p tsconfig.frontend.json")
        self.assertEqual(result.message, "CI runs tsc, but its settings leave it nothing to check")
        self.assertIn(NOTHING.format("tsconfig.frontend.json include: gone"), result.details)


class NearestProjectTests(unittest.TestCase):
    SOURCES: typing.ClassVar = {
        "package.json": '{"name": "app", "main": "src/index.ts"}',
        "src/index.ts": "export const a = 1;\n" * 30,
    }

    def test_a_run_reads_only_the_nearest_tsconfig_json(self) -> None:
        """pmndrs/zustand: examples/starter's own tsconfig does not widen a root run of the root tsconfig."""
        files = {
            **self.SOURCES,
            "tsconfig.json": '{"include": ["src"]}',
            "examples/starter/tsconfig.json": '{"include": ["./src/**/*"]}',
            "examples/starter/src/main.ts": "export const b = 1;\n" * 10,
        }
        self.assertEqual(_checked(files, "npx tsc --noEmit", parts={}).reached, 0.75)
        both = _checked(files, "npx tsc --noEmit && npx tsc -p examples/starter --noEmit", parts={})
        self.assertEqual(both.reached, 1.0, both)

    def test_its_include_exclude_and_files_decide_what_a_run_reaches(self) -> None:
        files = {**self.SOURCES, "legacy/old.ts": "export const b = 1;\n" * 10}
        for tsconfig in ('{"include": ["src"]}', '{"exclude": ["legacy"]}', '{"files": ["src/index.ts"]}'):
            with self.subTest(tsconfig=tsconfig):
                result = _checked({**files, "tsconfig.json": tsconfig}, "npx tsc --noEmit", parts={})
                self.assertEqual(result.reached, 0.75, result)


class NearestStrictnessTests(unittest.TestCase):
    """A run's strictness is the project file it reads, as its reach is: the nearest tsconfig.json (#903)."""

    SOURCES: typing.ClassVar = {
        "package.json": '{"name": "app", "main": "lib/index.ts"}',
        "lib/index.ts": "export const a = 1;\n" * 30,
    }

    def test_a_run_below_a_strict_tsconfig_json_is_strict(self) -> None:
        files = {**self.SOURCES, "tsconfig.json": f"{{{STRICT}}}"}
        for step in ("cd lib && npx tsc --noEmit", "cd lib && npx vitest --typecheck"):
            with self.subTest(step=step):
                result = _checked(files, step, parts={})
                self.assertIn("strict mode bonus: tsc (tsconfig.json)", result.message)

    def test_a_nearer_tsconfig_json_decides_the_strictness(self) -> None:
        files = {**self.SOURCES, "tsconfig.json": f"{{{STRICT}}}", "lib/tsconfig.json": '{"include": ["."]}'}
        for step in ("cd lib && npx tsc --noEmit", "cd lib && npx vitest --typecheck"):
            with self.subTest(step=step):
                self.assertNotIn("strict mode bonus", _checked(files, step, parts={}).message)


class ExtendedTests(unittest.TestCase):
    def test_a_project_file_inherits_the_keys_it_does_not_set(self) -> None:
        inherits = {"tsconfig.json": '{"extends": "./tsconfig.backend.json"}'}
        self.assertEqual(_unreached(inherits, "npx tsc --noEmit"), {"static/"})
        # Through two files, the second named without its suffix.
        twice = {**inherits, "tsconfig.tests.json": '{"extends": "./tsconfig"}'}
        self.assertEqual(_unreached(twice, "npx tsc -p tsconfig.tests.json"), {"static/"})

    def test_a_key_it_sets_replaces_the_inherited_one_even_when_empty(self) -> None:
        """compiler-explorer's tsconfig.tests.json: `"files": []`, its own `include`, `"exclude": []`."""
        extends = '"extends": "./tsconfig.backend.json"'
        tests = {"tsconfig.tests.json": f'{{{extends}, "files": [], "include": ["static/**/*.ts"], "exclude": []}}'}
        self.assertEqual(_unreached(tests, "npx tsc -p tsconfig.tests.json"), {"app.ts", "lib/"})
        only = {"tsconfig.tests.json": f'{{{extends}, "exclude": ["lib"]}}'}
        self.assertEqual(_unreached(only, "npx tsc -p tsconfig.tests.json"), {"lib/"})

    def test_what_it_inherits_is_said_of_the_file_that_sets_it(self) -> None:
        files = {"tsconfig.json": '{"extends": "./tsconfig.backend.json", "include": ["static"]}'}
        said = "tsconfig.json include: static; tsconfig.backend.json exclude: static"
        self.assertIn(NOTHING.format(said), _checked(files, "npx tsc --noEmit").details)

    def test_a_later_base_overrides_an_earlier_one_with_what_it_inherits(self) -> None:
        bases = {
            "tsconfig.a.json": '{"include": ["lib"]}',
            "tsconfig.b.json": '{"include": ["static"]}',
            "tsconfig.mid.json": '{"extends": "./tsconfig.b.json"}',
        }
        for extends, unreached in (
            ('["./tsconfig.a.json", "./tsconfig.b.json"]', {"app.ts", "lib/"}),
            ('["./tsconfig.b.json", "./tsconfig.a.json"]', {"app.ts", "static/"}),
            ('["./tsconfig.a.json", "./tsconfig.mid.json"]', {"app.ts", "lib/"}),
        ):
            with self.subTest(extends=extends):
                files = {**bases, "tsconfig.json": f'{{"extends": {extends}}}'}
                self.assertEqual(_unreached(files, "npx tsc --noEmit"), unreached)

    def test_a_base_s_patterns_are_relative_to_the_base(self) -> None:
        files = {
            "tsconfig.base.json": '{"exclude": ["static/b.ts"]}',
            "static/tsconfig.json": '{"extends": "../tsconfig.base"}',
        }
        result = _checked(files, "npx tsc -p static --noEmit")
        self.assertIn(NOTHING.format("tsconfig.base.json exclude: static/b.ts"), result.details)

    def test_a_pattern_under_configdir_is_relative_to_the_project_file_read(self) -> None:
        """TypeScript 5.5's `${configDir}`: a shared base names each project's own folders."""
        for base in ("tsconfig.base.json", "configs/tsconfig.base.json"):
            with self.subTest(base=base):
                files = {
                    base: f'{{"include": ["{ROOTED}/a.ts", "{ROOTED}//b.ts", "app.ts"], "exclude": ["{ROOTED}"]}}',
                    "lib/tsconfig.json": f'{{"extends": "../{base}", "exclude": []}}',
                    "static/tsconfig.json": f'{{"extends": "../{base}"}}',
                }
                self.assertEqual(_unreached(files, "npx tsc -p lib"), {"app.ts", "static/"})
                said = f"{base} include: a.ts, b.ts; {base} include: app.ts; {base} exclude: ."
                self.assertIn(NOTHING.format(said), _checked(files, "npx tsc -p static").details)
        # A pattern beside it stays relative to the base.
        mixed = {
            "tsconfig.base.json": f'{{"include": ["{ROOTED}/gone.ts", "lib/a.ts"]}}',
            "lib/tsconfig.json": '{"extends": "../tsconfig.base.json"}',
        }
        self.assertEqual(_unreached(mixed, "npx tsc -p lib"), {"app.ts", "static/"})

    def test_a_name_under_configdir_is_kept_whole(self) -> None:
        files = {
            "tsconfig.base.json": f'{{"include": ["{ROOTED}/Xml.ts"]}}',
            "lib/tsconfig.json": '{"extends": "../tsconfig.base.json"}',
            "lib/Xml.ts": "export const x = 1;\n" * 30,
        }
        self.assertEqual(_unreached(files, "npx tsc -p lib"), {"app.ts", "static/", "lib/a.ts"})

    def test_a_base_outside_the_project_or_in_a_package_is_not_read(self) -> None:
        for extends in ("@tsconfig/node22/tsconfig.json", "../tsconfig.backend.json"):
            with self.subTest(extends=extends):
                files = {"tsconfig.json": f'{{"extends": "{extends}", "exclude": ["lib"]}}'}
                self.assertEqual(_unreached(files, "npx tsc --noEmit"), {"lib/"})

    def test_only_extends_names_a_base(self) -> None:
        files = {
            "tsconfig.json": '{"files": ["./tsconfig.b.json"], "include": ["lib", "static"]}',
            "tsconfig.b.json": '{"exclude": ["lib"]}',
        }
        self.assertEqual(_unreached(files, "npx tsc --noEmit"), {"app.ts"})

    def test_a_cycle_of_bases_is_read_once(self) -> None:
        files = {
            "tsconfig.json": '{"extends": "./tsconfig.loop.json", "exclude": ["lib"]}',
            "tsconfig.loop.json": '{"extends": "./tsconfig.json", "include": ["lib", "static"]}',
        }
        self.assertEqual(_unreached(files, "npx tsc --noEmit"), {"app.ts", "lib/"})


class NearestTests(unittest.TestCase):
    """Tools that find their one settings file by folder alone (mypy, pyright)."""

    def test_what_leaves_a_run_nothing_is_what_the_nearest_file_sets(self) -> None:
        files = {"mypy.ini": "[mypy]\nfiles = gone\n", "plugins/mypy.ini": "[mypy]\nexclude = extra\n"}
        result = _checked(files, "mypy", parts=PYTHON)
        why = "mypy runs in CI but checks nothing (its settings leave it no file to check: mypy.ini files: gone)"
        self.assertIn(why, result.details)

    def test_a_nearer_file_that_sets_no_pattern_is_still_the_one_read(self) -> None:
        files = {"pyrightconfig.json": '{"include": ["app"]}', "plugins/pyrightconfig.json": '{"include": []}'}
        self.assertEqual(_unreached(files, "pyright -p plugins", parts=PYTHON), {"app/"})

    def test_a_run_in_a_folder_reads_the_nearest_file_at_or_above_it(self) -> None:
        # By depth, not by name: `+ext` sorts before the root's `.`.
        deep = {"+ext/deep/x.py": "x = 1\n" * 5, "+ext/deep/mypy.ini": "[mypy]\nexclude = gone\n"}
        files = {"mypy.ini": "[mypy]\nfiles = app\n", "+ext/mypy.ini": "[mypy]\nfiles = gone\n", **deep}
        self.assertEqual(_unreached(files, "cd +ext/deep && mypy .", parts=PYTHON), {"app/", "plugins/"})


if __name__ == "__main__":
    unittest.main()
