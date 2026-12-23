"""The list of actions that run none of the project's code (upstream #273) stays grouped, sorted, lower case, unique.

None of them is one the validator models as running commands.
"""

from __future__ import annotations

import re
import unittest

from project_validator.ci.inert_actions import INERT_ACTIONS, inert, script_calls, starts_programs
from project_validator.facts.expansion import known_actions

_ENTRY = re.compile(r"^[a-z0-9_.-]+/[a-z0-9_.-]+(?:/[a-z0-9_./-]+)?$")


class CuratedListTests(unittest.TestCase):
    def test_each_group_is_sorted_lower_case_and_well_formed(self) -> None:
        for group in INERT_ACTIONS:
            with self.subTest(group=group.does):
                self.assertEqual(list(group.actions), sorted(group.actions))
                self.assertEqual([entry for entry in group.actions if not _ENTRY.match(entry)], [])

    def test_each_action_is_listed_once(self) -> None:
        entries = [entry for group in INERT_ACTIONS for entry in group.actions]
        self.assertEqual(sorted({entry for entry in entries if entries.count(entry) > 1}), [])

    def test_no_listed_action_is_modelled_as_running_commands(self) -> None:
        modelled = {action.name.lower() for action in known_actions()}
        listed = {entry for group in INERT_ACTIONS for entry in group.actions}
        self.assertEqual(sorted(listed & modelled), [])

    def test_an_entry_covers_the_actions_under_its_path(self) -> None:
        self.assertTrue(inert("mitchellh/vouch/action/check-pr"))
        self.assertTrue(inert("Step-Security/Harden-Runner"))
        self.assertTrue(inert("actions/checkout"))
        self.assertFalse(inert("mitchellh/vouchers"))  # a prefix of a name is not its path
        self.assertFalse(inert("actions-ecosystem/action-add-labels"))  # GitHub's own are `actions/`, not `actions-`
        self.assertFalse(inert("crate-ci/typos"))  # it spell-checks the project

    def test_an_owner_is_never_trusted(self) -> None:
        """GitHub's own actions are listed by name: CodeQL's autobuild builds the project."""
        self.assertTrue(inert("github/codeql-action/init"))
        self.assertFalse(inert("github/codeql-action/autobuild"))
        self.assertFalse(inert("actions/some-new-action"))

    def test_a_github_script_that_starts_computed_programs_is_unknown(self) -> None:
        """A program or argument the script computes is not read (docs/rules.md section 6)."""
        self.assertFalse(starts_programs("actions/github-script", {"script": "await github.rest.issues.addLabels()"}))
        self.assertFalse(starts_programs("actions/github-script", {"script": "const m = /a/.exec(s)"}))
        for script in (
            "await exec.exec('git', ['rev-parse', ref])",
            "await exec.exec('npm', args)",
            "await exec.exec('git', [ref])",
            "await exec.exec('npm' + suffix)",
            "execSync('')",
            "execSync('make \"x')",
            "execSync(`make ${target}`)",
            "execSync('make | tee log')",
            "const cp = require('child_process'); cp.fork(path)",
        ):
            with self.subTest(script=script):
                self.assertTrue(starts_programs("actions/github-script", {"script": script}))

    def test_a_github_script_s_literal_calls_are_its_commands(self) -> None:
        def calls(script: str) -> list[tuple[tuple[str, ...], bool]]:
            return [
                (call.argv, call.checked) for call in script_calls("actions/github-script", {"script": script}) or ()
            ]

        self.assertEqual(calls("await exec.exec('npm', ['test'])"), [(("npm", "test"), True)])
        self.assertEqual(calls("await exec.getExecOutput('git', ['log'])"), [(("git", "log"), True)])
        self.assertEqual(calls("require('child_process').exec('make')"), [(("make",), False)])  # it never throws
        self.assertEqual(
            calls("execSync('git rev-parse HEAD', {encoding: 'utf8'})"), [(("git", "rev-parse", "HEAD"), True)]
        )
        self.assertEqual(calls("await exec.exec('make', [], {ignoreReturnCode: true})"), [(("make",), False)])
        # A nested call in the options does not end them (#835).
        nested = "exec.exec('make', ['test'], { cwd: path.join('a', 'b'), ignoreReturnCode: true })"
        self.assertEqual(calls(nested), [(("make", "test"), False)])
        self.assertEqual(calls("exec.exec('make', [], { cwd: f('}'), env: {A: '1'} })"), [(("make",), True)])
        self.assertEqual(calls("spawnSync('ls', [\n  '-l',\n])"), [(("ls", "-l"), False)])
        self.assertEqual(calls("execSync('echo \\'hi\\'')"), [(("echo", "hi"), True)])
        # The options end at their own closing brace, whatever follows; with no spaces; or at the script's end.
        for options in ("{}", "{cwd: 'x'}", "{env: {A: '}'}}"):
            with self.subTest(options=options):
                after = "ignoreReturnCode = 1; exec.exec('lint', [], {ignoreReturnCode: true})"
                script = f"exec.exec('make', [], {options}); {after}"
                self.assertEqual(calls(script), [(("make",), True), (("lint",), False)])
        self.assertEqual(calls("exec.exec('make',['x'],{ignoreReturnCode:true})"), [(("make", "x"), False)])
        self.assertEqual(calls("exec.exec('make', [], {cwd: 'x'"), [(("make",), True)])
        self.assertEqual(calls("execSync('make',{encoding:'utf8'})"), [(("make",), True)])
        self.assertEqual(calls("exec.exec('make', ['x'], options)"), [(("make", "x"), False)])  # may ignore the code


if __name__ == "__main__":
    unittest.main()
