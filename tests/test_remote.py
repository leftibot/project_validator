"""Other repositories' workflows and actions CI names, read from the cache; only --fetch uses the network (plan #552,
decided 2026-12-07)."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from emptyproof import remote
from emptyproof.checks.ci_present import ci_present
from emptyproof.core import Status
from emptyproof.facts import Command, Unknown
from tests.support import GITHUB_WORKFLOW, make_context, temp_project

_SHA = "0123456789abcdef0123456789abcdef01234567"
_WORKFLOW = {"on": {"workflow_call": {}}, "jobs": {"test": {"runs-on": "ubuntu-latest", "steps": [{"run": "pytest"}]}}}
_CALLER = {"on": {"pull_request": {}}, "jobs": {"check": {"uses": f"org/shared/.github/workflows/check.yml@{_SHA}"}}}


class _Cache:
    """A cache folder holding `files` (remote names to text), in use while entered: XDG_CACHE_HOME, or the home's
    `.cache` when `home` is true (and XDG_CACHE_HOME is unset)."""

    def __init__(self, files: dict[str, str], *, home: bool = False) -> None:
        self.folder = tempfile.TemporaryDirectory()
        cache = Path(self.folder.name, ".cache") if home else Path(self.folder.name)
        for name, text in files.items():
            ref, _, rest = name.removeprefix(remote.PREFIX).partition("/")
            path = Path(cache, "emptyproof", "remote", ref, *rest.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.home = home
        self.stack = contextlib.ExitStack()

    def __enter__(self) -> None:
        self.stack.enter_context(mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "" if self.home else self.folder.name}))
        if self.home:
            self.stack.enter_context(mock.patch.object(Path, "home", return_value=Path(self.folder.name)))

    def __exit__(self, *_: object) -> None:
        self.stack.close()
        self.folder.cleanup()


def _facts(files: dict[str, str]) -> tuple[list[str], list[str]]:
    with temp_project({GITHUB_WORKFLOW: json.dumps(_CALLER), **files}) as root:
        facts = make_context(root).facts
    return [command.line for command in facts.of(Command)], [unknown.reason for unknown in facts.of(Unknown)]


class RemoteReadingTests(unittest.TestCase):
    def test_a_cached_reusable_workflow_is_read_without_the_network(self) -> None:
        name = remote.reference("org/shared", ".github/workflows/check.yml", _SHA)
        with _Cache({name: json.dumps(_WORKFLOW)}), mock.patch.object(remote, "_get") as get:
            lines, _ = _facts({})
        get.assert_not_called()
        self.assertIn("pytest", lines)

    def test_without_xdg_cache_home_the_cache_is_the_home_s(self) -> None:
        name = remote.reference("org/shared", ".github/workflows/check.yml", _SHA)
        with _Cache({name: json.dumps(_WORKFLOW)}, home=True), mock.patch.object(remote, "_get") as get:
            lines, _ = _facts({})
        get.assert_not_called()
        self.assertIn("pytest", lines)

    def test_without_the_cache_or_fetch_it_is_unknown_and_says_how(self) -> None:
        with _Cache({}), mock.patch.object(remote, "_get") as get:
            _, reasons = _facts({})
        get.assert_not_called()
        self.assertTrue(any("--fetch fetches it" in reason for reason in reasons))

    def test_fetch_fetches_once_and_caches(self) -> None:
        with _Cache({}), mock.patch.object(remote, "_get", return_value=json.dumps(_WORKFLOW)) as get:
            name = remote.reference("org/shared", ".github/workflows/check.yml", _SHA)
            self.assertIsNotNone(remote.read(name, fetch=True))
            self.assertIsNotNone(remote.read(name, fetch=True))  # pinned: from the cache
            self.assertIsNotNone(remote.read(name))
        get.assert_called_once()

    def test_a_ref_that_can_move_is_fetched_again(self) -> None:
        with _Cache({}), mock.patch.object(remote, "_get", return_value="x") as get:
            name = remote.reference("org/shared", "action.yml", "v1")
            remote.read(name, fetch=True)
            remote.read(name, fetch=True)
        self.assertEqual(get.call_count, 2)

    def test_a_cached_composite_action_s_commands_are_read(self) -> None:
        """With those of the actions in its own repository it uses."""
        own = {"uses": "./.github/actions/types"}
        action = {"runs": {"using": "composite", "steps": [{"run": "ruff check .", "shell": "bash"}, own]}}
        types = {"runs": {"using": "composite", "steps": [{"run": "mypy .", "shell": "bash"}]}}
        step = {
            "on": {"pull_request": {}},
            "jobs": {"lint": {"runs-on": "ubuntu-latest", "steps": [{"uses": f"org/lint@{_SHA}"}]}},
        }
        cached = {
            remote.reference("org/lint", "action.yml", _SHA): json.dumps(action),
            remote.reference("org/lint", ".github/actions/types/action.yml", _SHA): json.dumps(types),
        }
        with _Cache(cached), temp_project({GITHUB_WORKFLOW: json.dumps(step)}) as root:
            lines = [command.line for command in make_context(root).facts.of(Command)]
        self.assertEqual(lines, ["ruff check .", "mypy ."])

    def test_a_matrix_from_the_caller_s_inputs_is_expanded(self) -> None:
        """tox: `include: ${{ fromJSON(inputs.include) }}` with the caller passing literal JSON."""
        called = {
            "on": {"workflow_call": {"inputs": {"include": {"type": "string"}}}},
            "jobs": {
                "test": {
                    "runs-on": "ubuntu-latest",
                    "strategy": {"matrix": {"include": "${{ fromJSON(inputs.include) }}"}},
                    "steps": [{"run": "tox run -e ${{ matrix.env }}"}],
                }
            },
        }
        uses = f"org/shared/.github/workflows/check.yml@{_SHA}"
        include = '[{"env": "type"}, {"env": "dev"}]'
        caller = {"on": {"pull_request": {}}, "jobs": {"check": {"uses": uses, "with": {"include": include}}}}
        name = remote.reference("org/shared", ".github/workflows/check.yml", _SHA)
        with _Cache({name: json.dumps(called)}), temp_project({GITHUB_WORKFLOW: json.dumps(caller)}) as root:
            lines = {command.line for command in make_context(root).facts.of(Command)}
        self.assertTrue({"tox run -e type", "tox run -e dev"} <= lines)

    def test_a_fetched_workflow_s_steps_are_the_project_s_ci(self) -> None:
        """hapi: CI whose one job calls another repository's workflow is not a placeholder."""
        name = remote.reference("org/shared", ".github/workflows/check.yml", _SHA)
        with _Cache({name: json.dumps(_WORKFLOW)}), temp_project({GITHUB_WORKFLOW: json.dumps(_CALLER)}) as root:
            result = ci_present.run(make_context(root))
        self.assertEqual(result.status, Status.PASS)

    def test_a_fetched_workflow_that_only_echoes_is_a_placeholder(self) -> None:
        """Its steps are the caller's job's (#917): what they run decides, here nothing."""
        name = remote.reference("org/shared", ".github/workflows/check.yml", _SHA)
        echoes = {**_WORKFLOW, "jobs": {"test": {"runs-on": "ubuntu-latest", "steps": [{"run": "echo hi"}]}}}
        with _Cache({name: json.dumps(echoes)}), temp_project({GITHUB_WORKFLOW: json.dumps(_CALLER)}) as root:
            result = ci_present.run(make_context(root))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("only echo", result.message)

    def test_a_remote_workflow_called_through_a_local_one_is_read_as_the_call_runs_it(self) -> None:
        """Run on its own repository's pull requests, not this one's: the call is what runs it here."""
        name = remote.reference("org/shared", ".github/workflows/check.yml", _SHA)
        shared = {**_WORKFLOW, "on": {"workflow_call": {}, "pull_request": {}}}
        caller = {"on": {"pull_request": {}}, "jobs": {"call": {"uses": "./.github/workflows/a.yml"}}}
        middle = {
            "on": {"workflow_call": {}},
            "jobs": {"check": {"uses": f"org/shared/.github/workflows/check.yml@{_SHA}"}},
        }
        files = {GITHUB_WORKFLOW: json.dumps(caller), ".github/workflows/a.yml": json.dumps(middle)}
        with _Cache({name: json.dumps(shared)}), temp_project(files) as root:
            [command] = make_context(root).facts.of(Command)
        self.assertEqual((command.line, command.job.rpartition(" → ")[2]), ("pytest", f"{name}:test"))

    def test_dot_paths_in_a_remote_file_are_in_its_repository(self) -> None:
        name = remote.reference("org/shared", ".github/workflows/check.yml", _SHA)
        self.assertEqual(
            remote.beside(name, ".github/actions/setup"),
            remote.reference("org/shared", ".github/actions/setup", _SHA),
        )

    def test_a_fetch_reads_the_text_or_nothing_when_it_fails(self) -> None:
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"text"
        with mock.patch("urllib.request.urlopen", return_value=response):
            self.assertEqual(remote._get("https://example.invalid/x"), "text")
        with mock.patch("urllib.request.urlopen", side_effect=OSError):
            self.assertIsNone(remote._get("https://example.invalid/x"))

    def test_a_remote_action_is_named_as_a_workflow_writes_it(self) -> None:
        name = remote.reference("org/lint", "action.yml", "v1")
        self.assertEqual(remote.shown(name), "org/lint/action.yml@v1")

    def test_a_malformed_name_reads_nothing(self) -> None:
        with mock.patch.object(remote, "_get") as get:
            self.assertIsNone(remote.read(f"{remote.PREFIX}v1/org/../x", fetch=True))
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class RemoteUpdatesTests(unittest.TestCase):
    def test_references_inside_a_fetched_action_are_not_the_project_s_to_update(self) -> None:
        from emptyproof.checks.dependency_updates import dependency_updates

        action = {"runs": {"using": "composite", "steps": [{"uses": "actions/cache@v4"}]}}
        step = {
            "on": {"pull_request": {}},
            "jobs": {"lint": {"runs-on": "ubuntu-latest", "steps": [{"uses": f"org/lint@{_SHA}"}]}},
        }
        updates = {
            "version": 2,
            "updates": [
                {
                    "package-ecosystem": "github-actions",
                    "directory": "/",
                    "schedule": {"interval": "weekly"},
                    "cooldown": {"default-days": 3},
                }
            ],
        }
        cached = {remote.reference("org/lint", "action.yml", _SHA): json.dumps(action)}
        files = {GITHUB_WORKFLOW: json.dumps(step), ".github/dependabot.yml": json.dumps(updates)}
        with _Cache(cached), temp_project(files) as root:
            result = dependency_updates.run(make_context(root))
        self.assertEqual(result.status, Status.PASS, result.message)
