"""Files with a published schema (dependabot.yml, issue forms): CI validates each (ground-truth rule 12)."""

from __future__ import annotations

import unittest

from project_validator.core import Options, Placed, Status
from project_validator.policy.published_schemas import published
from tests.support import github_job, make_context, temp_project

DEPENDABOT = {".github/dependabot.yml": "version: 2\nupdates: []\n"}
FORM = {".github/ISSUE_TEMPLATE/bug.yml": "name: Bug\ndescription: A bug\nbody: []\n"}
VALIDATE_DEPENDABOT = "check-jsonschema --builtin-schema vendor.dependabot .github/dependabot.yml"


def _place(files: dict[str, str], options: Options | None = None) -> Placed:
    with temp_project(files) as root:
        found = published(make_context(root, options))
    assert found is not None  # noqa: S101 - every case here has a file with a published schema
    return found


def _status(files: dict[str, str]) -> tuple[Status, str]:
    found = _place(files)
    return found.result.status, found.result.message


class PublishedSchemaTests(unittest.TestCase):
    def test_a_file_no_ci_step_validates_fails(self) -> None:
        self.assertEqual(_status(DEPENDABOT)[0], Status.FAIL)

    def test_the_place_is_the_whole_project_s_published_schemas(self) -> None:
        for files in (DEPENDABOT, {**DEPENDABOT, **github_job("ubuntu-latest", VALIDATE_DEPENDABOT)}):
            found = _place(files)
            self.assertEqual((found.ecosystem, found.unit), ("Published schemas", "."))

    def test_the_unvalidated_files_are_counted_and_the_validated_share_kept(self) -> None:
        files = {**DEPENDABOT, **FORM, ".readthedocs.yaml": "version: 2\n"}
        found = _place({**files, **github_job("ubuntu-latest", VALIDATE_DEPENDABOT)}).result
        self.assertEqual(
            (found.status, found.message, found.fill),
            (Status.FAIL, "2 of 3 files with a published schema are not validated in CI", 1 / 3),
        )

    def test_each_file_is_one_item(self) -> None:
        """Whatever its size: the validated dependabot.yml has two lines, the unvalidated .readthedocs.yaml one."""
        files = {**DEPENDABOT, ".readthedocs.yaml": "version: 2\n", **github_job("ubuntu-latest", VALIDATE_DEPENDABOT)}
        self.assertEqual(dict(_place(files).result.histogram), {("absent",): 0.5, (): 0.5})

    def test_vendored_and_test_files_are_not_the_project_s(self) -> None:
        copies = {"third_party/lib/.readthedocs.yaml": "version: 2\n", "tests/data/.readthedocs.yaml": "version: 2\n"}
        found = _place({**DEPENDABOT, **copies, **github_job("ubuntu-latest", VALIDATE_DEPENDABOT)}).result
        self.assertEqual(found.message, "CI validates 1 file with a published schema")

    def test_a_file_not_validated_beside_a_command_not_read_is_unknown(self) -> None:
        """The command may validate it (docs/rules.md section 1, rule 2)."""
        files = {**DEPENDABOT, **github_job("ubuntu-latest", "${{ inputs.validate }}")}
        found = _place(files).result
        self.assertEqual(found.status, Status.UNKNOWN)
        self.assertTrue(found.message.startswith("whether CI validates the files with a published schema is unknown"))
        self.assertEqual(_place(files, Options(allow_unknown=True)).result.status, Status.FAIL)

    def test_check_jsonschema_naming_the_file_validates_it(self) -> None:
        self.assertEqual(_status({**DEPENDABOT, **github_job("ubuntu-latest", VALIDATE_DEPENDABOT)})[0], Status.PASS)

    def test_a_path_or_glob_from_dot_slash_validates_it(self) -> None:
        renovate = {"conf/renovate.json": '{"extends": []}\n', ".github/renovate.json": '{"extends": []}\n'}
        for files, line in (
            (
                renovate,
                "check-jsonschema --builtin-schema vendor.renovate ./conf/renovate.json ./.github/renovate.json",
            ),
            (FORM, "check-jsonschema --builtin-schema vendor.github-issue-forms './.github/ISSUE_TEMPLATE/*.yml'"),
            # Options may follow the files.
            (
                renovate,
                "check-jsonschema ./conf/renovate.json ./.github/renovate.json --builtin-schema vendor.renovate",
            ),
        ):
            with self.subTest(line=line):
                self.assertEqual(_status({**files, **github_job("ubuntu-latest", line)})[0], Status.PASS)

    def test_a_glob_matching_the_file_validates_it(self) -> None:
        line = "check-jsonschema --builtin-schema vendor.github-issue-forms .github/ISSUE_TEMPLATE/*.yml"
        status, message = _status({**FORM, **github_job("ubuntu-latest", line)})
        self.assertEqual((status, message), (Status.PASS, "CI validates 1 file with a published schema"))
