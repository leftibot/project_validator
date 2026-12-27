from __future__ import annotations

import unittest

from project_validator.checks.type_checking import type_checking
from project_validator.core import Result, Status
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.go import GO
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from tests.support import FIXTURES, WELL_CONFIGURED_PYTHON, ci, github_job, make_context, run_as

HINT = "consider running a type checker in CI: mypy, pyright (or basedpyright), pyrefly check or ty check"
STRICT_HINT = (
    "consider enabling strict mode: strict = true in [tool.mypy] (or mypy --strict) or pyright's "
    "typeCheckingMode = strict"
)


class TypeCheckingTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, type_checking, files, PYTHON)

    def test_applies_to_python_only_of_the_built_in_ecosystems(self) -> None:
        self.assertIn("Python", type_checking.languages)
        for ecosystem in (CXX, RUST, GO):
            with self.subTest(ecosystem.label):
                self.assertFalse(ecosystem.languages & type_checking.languages)

    def test_the_well_configured_project_passes_with_the_bonus(self) -> None:
        expected = Result.passed("mypy (pyproject.toml) runs; strict mode bonus: mypy (pyproject.toml)")
        self.assertEqual(self._run(WELL_CONFIGURED_PYTHON), expected)

    def test_compiled_ecosystems_are_skipped(self) -> None:
        self.assertEqual(type_checking.run(make_context(FIXTURES / "well_configured_cpp")).status, Status.SKIP)

    def test_fails_when_no_type_checker_runs(self) -> None:
        self.assertEqual(self._run(ci("pytest")), Result.failed("no type checker runs", HINT))

    def test_any_type_checker_passes_and_suggests_strict_mode(self) -> None:
        cases = {
            "mypy src": "mypy",
            "dmypy run -- src": "mypy",
            "basedpyright": "pyright",
            "npx pyright": "pyright",
            "pyrefly check": "pyrefly",
            "uvx ty check": "ty",
        }
        for command, checker in cases.items():
            with self.subTest(command):
                self.assertEqual(self._run(ci(command)), Result.passed(f"{checker} runs", STRICT_HINT))

    def test_ty_must_be_checking(self) -> None:
        self.assertEqual(self._run(ci("pip install ty")).status, Status.FAIL)

    def test_a_pre_commit_hook_runs_mypy_where_pre_commit_runs(self) -> None:
        hooks = "repos:\n  - repo: https://github.com/pre-commit/mirrors-mypy\n    hooks:\n      - id: mypy\n"
        on_pre_commit_ci = {".pre-commit-config.yaml": f"ci: {{}}\n{hooks}"}
        self.assertEqual(self._run(on_pre_commit_ci), Result.passed("mypy runs", STRICT_HINT))
        never = {".pre-commit-config.yaml": hooks, **github_job("ubuntu-latest", "echo built")}
        self.assertEqual(self._run(never).status, Status.FAIL)

    def test_names_every_checker_that_runs(self) -> None:
        self.assertEqual(self._run(ci("mypy .", "pyright")), Result.passed("mypy and pyright run", STRICT_HINT))

    def test_fails_when_a_checker_is_configured_but_not_run(self) -> None:
        cases = {
            "mypy.ini": ("[mypy]\n", "mypy"),
            "setup.cfg": ("[mypy]\nwarn_unused_ignores = True\n", "mypy"),
            "pyrightconfig.json": ("{}", "pyright"),
            "pyrefly.toml": ("", "pyrefly"),
            "ty.toml": ("", "ty"),
        }
        for path, (text, checker) in cases.items():
            with self.subTest(path):
                result = self._run({path: text})
                expected = (Status.FAIL, f"{checker} is configured ({path}) but does not run", (HINT,))
                self.assertEqual((result.status, result.message, result.details), expected)

    def test_pyproject_sections_configure_checkers(self) -> None:
        pyproject = (
            "[project]\nname = 'x'\n\n[tool.basedpyright]\npythonVersion = '3.13'\n\n"
            "[tool.ty.rules]\nunresolved-import = 'error'\n"
        )
        result = self._run({"pyproject.toml": pyproject})
        message = (
            "pyright is configured (pyproject.toml) but does not run; "
            "ty is configured (pyproject.toml) but does not run"
        )
        self.assertEqual((result.status, result.message, result.details), (Status.FAIL, message, (HINT,)))

    def test_strict_mode_is_found_where_it_is_enabled(self) -> None:
        cases: tuple[tuple[str, dict[str, str], str], ...] = (
            ("mypy (pyproject.toml)", {"pyproject.toml": "[tool.mypy]\nstrict = true\n"}, "mypy src"),
            ("mypy (mypy.ini)", {"mypy.ini": "[mypy]\npython_version = 3.13\nstrict = True\n"}, "mypy src"),
            ("mypy (setup.cfg)", {"setup.cfg": "[mypy]\nstrict = 1\n"}, "mypy src"),
            ("mypy", {}, "mypy --strict src"),
            ("pyright (pyrightconfig.json)", {"pyrightconfig.json": '{"typeCheckingMode": "strict"}'}, "pyright"),
            (
                "pyright (pyproject.toml)",
                {"pyproject.toml": '[tool.basedpyright]\ntypeCheckingMode = "all"\n'},
                "basedpyright",
            ),
        )
        for where, files, command in cases:
            with self.subTest(where):
                result = self._run({**files, **ci(command)})
                self.assertEqual(result.status, Status.PASS)
                self.assertTrue(result.message.endswith(f"; strict mode bonus: {where}"), result.message)

    def test_strict_settings_elsewhere_are_not_strict_mode(self) -> None:
        files = {
            "pyproject.toml": "[tool.mypy]\nstrict = false\n",
            "setup.cfg": "[mypy]\nwarn_unused_ignores = True\n\n[other]\nstrict = true\n",
            "pyrightconfig.json": '{"typeCheckingMode": "basic"}',
        }
        result = self._run({**files, **ci("mypy src")})
        self.assertEqual(result.details, (STRICT_HINT,))


class PyrightReadTests(unittest.TestCase):
    def test_a_run_without_settings_reads_none(self) -> None:
        """pyright with no typeCheckingMode read names no setting it read (#913)."""
        from project_validator.ecosystems.python.analysis import PYRIGHT
        from tests.support import command as a_command
        from tests.support import project_facts

        run = PYRIGHT.claims(a_command("pyright"), project_facts({"app.py": ""}))
        self.assertEqual((run is not None, run.read if run else None), (True, ()))


class PythonSettingsTests(unittest.TestCase):
    """python_settings called at test time, as mutation testing needs: its readers are made at import (#913)."""

    def _read(
        self, path: str, text: str, tables: tuple[str, ...], section: str | None
    ) -> list[tuple[str, str, str, object]]:
        from project_validator.ecosystems.python.analysis import python_settings
        from project_validator.facts import Setting

        read = python_settings("t", tables=tables, section=section)
        found = (fact for fact in read(path, text) if isinstance(fact, Setting))
        return sorted((setting.origin.path, setting.tool, setting.key, setting.value) for setting in found)

    def test_each_kind_of_file_is_read_as_its_tool_reads_it(self) -> None:
        tables = "[tool.a]\nx = 1\n[tool.b]\ny = 2\n[tool.c]\nz = 3\n"
        cases: tuple[tuple[str, str, tuple[str, ...], str | None, list[tuple[str, object]]], ...] = (
            ("pyproject.toml", tables, ("a", "b"), None, [("x", 1), ("y", 2)]),
            ("t.toml", "x = 1\n", (), None, [("x", 1)]),
            ("t.json", '{"x": 1 // a comment\n}', (), None, [("x", 1)]),
            ("setup.cfg", "[t]\nx = 1\n[other]\ny = 2\n", (), "t", [("x", "1")]),
            (".trc", "[a]\nx = 1\n[b]\ny = 2\n", (), None, [("a.x", "1"), ("b.y", "2")]),
        )
        for path, text, tables_read, section, expected in cases:
            with self.subTest(path=path):
                found = self._read(path, text, tables_read, section)
                self.assertEqual(found, [(path, "t", key, value) for key, value in expected])
