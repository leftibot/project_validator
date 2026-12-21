from __future__ import annotations

import re
import unittest
from collections.abc import Mapping

from project_validator.checks.security_policy import HINT, security_policy
from project_validator.core import Result, Status
from project_validator.evidence import documents
from tests.support import FIXTURES, make_context, temp_project

# GitHub's default SECURITY.md (Insights > Community standards > Security policy), as it is proposed.
GITHUB_TEMPLATE = """# Security Policy

## Supported Versions

Use this section to tell people about which versions of your project are
currently being supported with security updates.

| Version | Supported          |
| ------- | ------------------ |
| 5.1.x   | :white_check_mark: |
| 5.0.x   | :x:                |
| 4.0.x   | :white_check_mark: |
| < 4.0   | :x:                |

## Reporting a Vulnerability

Use this section to tell people how to report a vulnerability.

Tell them where to go, how often they can expect to get an update on a
reported vulnerability, what to expect if the vulnerability is accepted or
declined, etc.
"""
TABLE = GITHUB_TEMPLATE.partition("| Version")[2].partition("\n\n")[0]


def _run(files: Mapping[str, str]) -> Result:
    with temp_project(files) as root:
        return security_policy.run(make_context(root))


class SecurityPolicyTests(unittest.TestCase):
    def test_applies_to_every_language(self) -> None:
        self.assertEqual(security_policy.languages, frozenset())

    def test_passes_with_the_well_configured_fixture(self) -> None:
        result = security_policy.run(make_context(FIXTURES / "well_configured_cpp"))
        self.assertEqual(result, Result.passed("SECURITY.md says how to report a vulnerability"))

    def test_fails_without_a_security_policy(self) -> None:
        for files in ({}, {"src/SECURITY.md": "mail security@example.com"}):
            with self.subTest(files=list(files)):
                self.assertEqual(_run(files), Result.failed("no security policy", HINT))

    def test_a_policy_says_how_to_report(self) -> None:
        ways = {
            "an email address": "Mail security@example.org.",
            "a link": "Use https://example.com/report.",
            "private vulnerability reporting": "Use GitHub's Private Vulnerability Reporting.",
            "security advisories": "Open a draft security advisory.",
        }
        for way, text in ways.items():
            with self.subTest(way):
                self.assertEqual(_run({"SECURITY.md": text}).status, Status.PASS)

    def test_an_email_address_written_out_says_how_to_report(self) -> None:
        """An address spelled out against harvesters (`@` and `.` as words, in brackets or not) is still an address
        (upstream #454)."""
        vernemq = "For any reports and/or questions, contact us at:\ncontact @ octavolabs com.\n"
        whoops = "Please report vulnerabilities over email, by sending an email to `denis` at `sokolov` dot `cc`."
        for text in (
            vernemq,
            whoops,
            "security [at] example [dot] com",
            "security at example dot com",
            "security AT example DOT org",
            "security (at) example.com",
            "security <at> mail.example.org",
            "security [ at ] example [ dot ] co [ dot ] uk",
            "contact @ example.org",
        ):
            with self.subTest(text):
                self.assertEqual(
                    _run({"SECURITY.md": text}), Result.passed("SECURITY.md says how to report a vulnerability")
                )

    def test_prose_is_no_written_out_address(self) -> None:
        """Ordinary sentences with `at`, `dot` and domain names say nothing of how to report."""
        for text in (
            "Please look at the issue tracker before reporting.",
            "We publish at most one dot release a year.",
            "Find the documentation at docs.example.com.",
            "Mention @ maintainers in the issue.",
            "We meet at noon. Org members are notified.",
            "Reports are answered at our discretion dot by dot.",
        ):
            with self.subTest(text):
                self.assertEqual(_run({"SECURITY.md": text}).status, Status.WARN)

    def test_a_policy_is_found_where_forges_look_for_it(self) -> None:
        for path in ("SECURITY.md", "security.rst", ".github/SECURITY.md", "docs/SECURITY.txt", "SECURITY"):
            with self.subTest(path):
                result = _run({path: "security@example.com"})
                self.assertEqual(result, Result.passed(f"{path} says how to report a vulnerability"))

    def test_warns_when_the_policy_does_not_say_how_to_report(self) -> None:
        result = _run({"SECURITY.md": "We take security seriously.\n"})
        self.assertEqual(
            result, Result.warned("SECURITY.md does not say how to report a vulnerability", HINT, cause="core-only")
        )
        result = _run({"SECURITY.md": "Nothing here.", ".github/SECURITY.md": "security@example.com"})
        self.assertEqual(result.message, ".github/SECURITY.md says how to report a vulnerability")

    def test_githubs_template_is_no_policy(self) -> None:
        """The stock template, committed as GitHub proposes it, says nothing (upstream #480)."""
        result = _run({"SECURITY.md": GITHUB_TEMPLATE})
        self.assertEqual(
            result,
            Result.failed(
                "SECURITY.md is GitHub's template, not a policy: it still says \"Use this section to tell people how "
                'to report a vulnerability"',
                HINT,
            ),
        )

    def test_a_template_section_left_unfilled_is_no_policy(self) -> None:
        """A contact added beside the template's instructions or sample versions leaves the section unfilled; the
        instructions match across line breaks and case."""
        texts = {
            "Tell them where to go, how often they can expect to get an update on a\nreported vulnerability. "
            "security@example.org": 'it still says "Tell them where to go, how often they can expect to get an '
            'update on a reported vulnerability"',
            f"| Version{TABLE}\n\nMail security@example.org.": "it still lists the template's sample versions "
            "(5.1.x, 5.0.x, 4.0.x, < 4.0)",
        }
        for text, why in texts.items():
            with self.subTest(why):
                result = _run({"SECURITY.md": text})
                self.assertEqual(result, Result.failed(f"SECURITY.md is GitHub's template, not a policy: {why}", HINT))

    def test_a_filled_in_template_is_a_policy(self) -> None:
        """A section with the project's own content (a versions table, even listing a sample version, or a reporting
        section) is filled in."""
        pdm = GITHUB_TEMPLATE.replace(TABLE, "\n| Latest minor version | :white_check_mark: |").replace(
            GITHUB_TEMPLATE.partition("## Reporting a Vulnerability")[2], "\nMail me@frostming.com.\n"
        )
        celery = (
            "| Version | Supported |\n| --- | --- |\n| 5.4.x | yes |\n| 5.1.x | no |\n| < 5.0 | no |\n\nMail a@b.org"
        )
        for name, text in {"pdm": pdm, "celery": celery}.items():
            with self.subTest(name):
                self.assertEqual(_run({"SECURITY.md": text}).status, Status.PASS)
        # A filled-in policy elsewhere is the one that counts.
        result = _run({"SECURITY.md": GITHUB_TEMPLATE, ".github/SECURITY.md": "security@example.com"})
        self.assertEqual(result.message, ".github/SECURITY.md says how to report a vulnerability")


class DocumentsTests(unittest.TestCase):
    def test_finds_documents_in_order_of_their_directories(self) -> None:
        files = {"docs/NOTES.md": "", ".github/notes": "", "notes.txt": "", "src/notes.md": "", "docs/notes/x": ""}
        with temp_project(files) as root:
            found = documents(make_context(root), re.compile(r"notes(?:\.\w+)?", re.IGNORECASE))
        self.assertEqual(found, ["notes.txt", ".github/notes", "docs/NOTES.md"])
