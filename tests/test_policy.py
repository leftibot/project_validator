"""The policy tables (upstream #440) are checked against the code: misspellings, unknown names and bad globs fail.

Changing a number that moves the score without bumping `SCORE_VERSION` fails too.
"""

from __future__ import annotations

import re
import unittest
from fnmatch import translate
from importlib.resources import files
from pathlib import Path

from project_validator import core, limits, policy_tables, yaml_support
from project_validator.build_systems.autotools import automake, configure
from project_validator.build_systems.cmake import evaluation as cmake_evaluation
from project_validator.build_systems.cmake import values as cmake_values
from project_validator.build_systems.meson import evaluation as meson_evaluation
from project_validator.ecosystems import build_systems, file_formats
from project_validator.facts import conditions, expansion, shell_values, wellformed
from project_validator.facts.suppressions import BLANKET, FILE, GLOBAL, KEY, STYLISTIC, known_disablers, known_markers
from project_validator.facts.tools import known_tools
from project_validator.plugins import discover
from project_validator.score import (
    EXTRA,
    EXTRA_CREDIT,
    FAMILIES,
    FLOOR,
    PENALTY,
    POLICY_DIGEST,
    PRIORITY,
    SCORE_VERSION,
    SMALLEST_STEP,
    priority_of,
    weight_of,
)
from project_validator.strength import BELOW, COVERED, DENSITY, MOST_DENSITY, WEIGHTS
from project_validator.test_idioms import listed
from project_validator.tools import licenses, scanners
from tests.support import temp_project


class LoadingTests(unittest.TestCase):
    def test_each_table_is_a_toml_file_shipped_in_the_package(self) -> None:
        shipped = sorted(
            entry.name for entry in (files("project_validator") / "policy").iterdir() if entry.name.endswith(".toml")
        )
        self.assertEqual(shipped, sorted(f"{name}.toml" for name in policy_tables.TABLES))

    def test_the_tables_are_the_toml_files_found_by_name(self) -> None:
        with temp_project({"b.toml": "", "a.toml": "", "notes.txt": ""}) as root:
            self.assertEqual(policy_tables.tables(root), ("a", "b"))

    def test_each_table_opens_with_a_comment_that_says_what_it_is(self) -> None:
        for name in policy_tables.TABLES:
            with self.subTest(table=name):
                first = (files("project_validator") / "policy" / f"{name}.toml").read_text(encoding="utf-8")
                self.assertRegex(first.partition("\n")[0], r"^# \S")

    def test_a_table_is_read_once_and_is_a_mapping(self) -> None:
        self.assertIs(policy_tables.load("score"), policy_tables.load("score"))
        self.assertIn("priority", policy_tables.load("score"))

    def test_an_unknown_table_is_an_error(self) -> None:
        with self.assertRaises(KeyError):
            policy_tables.load("weights")

    def test_the_digest_ignores_line_endings(self) -> None:
        self.assertEqual(policy_tables.digest_text("a = 1\r\nb = 2\r\n"), policy_tables.digest_text("a = 1\nb = 2\n"))
        self.assertNotEqual(policy_tables.digest_text("a = 1\n"), policy_tables.digest_text("a = 2\n"))


class ScoreVersionTests(unittest.TestCase):
    def test_changing_a_scored_table_bumps_the_score_version(self) -> None:
        """Changing the strength, score or diagnostics files needs a `SCORE_VERSION` bump, changelog and new digest."""
        self.assertEqual(
            policy_tables.digest(*policy_tables.SCORED),
            POLICY_DIGEST,
            f"a scored policy file changed: bump SCORE_VERSION (now {SCORE_VERSION}), add a changelog entry, and set "
            f"POLICY_DIGEST to {policy_tables.digest(*policy_tables.SCORED)!r}",
        )


class StrengthTableTests(unittest.TestCase):
    def test_every_kind_scope_and_justification_has_a_weight_from_0_to_1(self) -> None:
        expected = {
            (kind, scope, justified)
            for kind in (BLANKET, KEY, STYLISTIC)
            for scope in (GLOBAL, FILE)
            for justified in (False, True)
        }
        self.assertEqual(set(WEIGHTS), expected)
        self.assertEqual([weight for weight in WEIGHTS.values() if not 0 <= weight <= 1], [])

    def test_a_reason_never_costs_more_and_a_file_never_more_than_everywhere(self) -> None:
        for kind in (BLANKET, KEY, STYLISTIC):
            with self.subTest(kind=kind):
                for scope in (GLOBAL, FILE):
                    self.assertLessEqual(WEIGHTS[kind, scope, True], WEIGHTS[kind, scope, False])
                self.assertLessEqual(WEIGHTS[kind, FILE, False], WEIGHTS[kind, GLOBAL, False])

    def test_the_numbers_are_the_documented_ones(self) -> None:
        self.assertEqual((COVERED, DENSITY, MOST_DENSITY, BELOW), (0.5, 0.005, 0.5, 0.8))
        self.assertEqual(WEIGHTS[BLANKET, GLOBAL, False], 1.0)
        self.assertEqual((WEIGHTS[KEY, GLOBAL, False], WEIGHTS[KEY, FILE, True]), (0.25, 0.02))


class DiagnosticsTableTests(unittest.TestCase):
    def test_every_tool_in_the_file_turns_diagnostics_off_somewhere(self) -> None:
        """Tools whose configuration turns diagnostics off have a table; without one, every rule finds bugs."""
        configured = {disabler.tool for disabler in known_disablers()} | {"compiler"}
        inline = {marker.tool for marker in known_markers()}
        self.assertEqual(sorted(set(policy_tables.load("diagnostics")) - configured - inline), [])
        self.assertEqual(sorted(configured - set(policy_tables.load("diagnostics"))), [])

    def test_each_entry_has_only_known_fields_and_well_formed_globs(self) -> None:
        for tool, entry in policy_tables.load("diagnostics").items():
            with self.subTest(tool=tool):
                self.assertLessEqual(set(entry), {"blanket", "key", "key_of", "reasons"})
                self.assertIn(entry.get("key_of", tool), policy_tables.load("diagnostics"))
                globs = [*entry.get("key", ()), *(reason["glob"] for reason in entry.get("reasons", ()))]
                for glob in globs:
                    re.compile(translate(glob))
                    self.assertEqual(glob, glob.strip())
                self.assertEqual(len(globs), len(set(globs)), "a glob is listed twice")
                for reason in entry.get("reasons", ()):
                    self.assertEqual(set(reason), {"glob", "why"})
                    self.assertTrue(reason["why"])

    def test_a_diagnostic_with_a_reason_finds_bugs(self) -> None:
        disabler = next(found for found in known_disablers() if found.tool == "clang-tidy")
        self.assertEqual(disabler.kind("hicpp-signed-bitwise"), KEY)
        self.assertIn("sign bit", disabler.why("hicpp-signed-bitwise"))
        self.assertEqual(disabler.kind("readability-magic-numbers"), STYLISTIC)
        self.assertEqual(disabler.kind("*"), BLANKET)


class TestIdiomsTableTests(unittest.TestCase):
    def test_each_entry_is_a_tool_that_suppresses_with_only_known_fields(self) -> None:
        table = policy_tables.load("test_idioms")
        suppressing = {disabler.tool for disabler in known_disablers()} | {marker.tool for marker in known_markers()}
        for tool, entry in table.items():
            with self.subTest(tool=tool):
                self.assertIn(tool, suppressing)
                self.assertLessEqual(set(entry), {"rules", "rules_of"})
                self.assertIn(entry.get("rules_of", tool), table)

    def test_ruff_borrows_flake8s_codes_and_adds_its_own(self) -> None:
        self.assertEqual(listed("ruff check"), listed("flake8") | {"PLR2004"})
        self.assertIn("S101", listed("flake8"))
        self.assertEqual(listed("cppcheck"), frozenset())


class ScoreTableTests(unittest.TestCase):
    def test_the_priorities_name_known_checks_once_each(self) -> None:
        checks = {check.name for check in discover().checks}
        groups = policy_tables.load("score")["priority"]["groups"].values()
        listed = [check for group in groups for check in group["checks"]]
        self.assertEqual(sorted(set(listed) - checks), [])
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual(sorted(set(listed) - set(PRIORITY)), [])
        self.assertEqual(sorted(EXTRA_CREDIT - checks), [])

    def test_every_check_says_how_it_is_scored(self) -> None:
        """`full` earns points; `penalty`, a defect the validator finds itself, only takes them away (#933)."""
        scored = policy_tables.load("score")["scored"]
        self.assertEqual(sorted(scored), sorted(check.name for check in discover().checks))
        self.assertEqual(set(scored.values()), {"full", "penalty"})
        self.assertEqual(
            PENALTY, {"data-wellformed", "repository-hygiene", "committed-artifacts", "large-files", "ci-current"}
        )

    def test_a_group_weighs_its_checks_and_every_other_check_the_default(self) -> None:
        """To rescale a group of gates, change its one weight; to move a gate, move its name (upstream #492)."""
        table = policy_tables.load("score")["priority"]
        self.assertEqual(table["default"], 1.0)
        self.assertEqual(priority_of("no-such-check"), table["default"])
        for group in table["groups"].values():
            self.assertEqual({PRIORITY[check] for check in group["checks"]}, {group["weight"]})
        self.assertEqual([check for check, weight in PRIORITY.items() if weight == table["default"]], [])

    def test_the_families_group_known_tools(self) -> None:
        """Tools are named as the validator names them (`ruff check`, not `ruff`); a family is only a label."""
        names = {tool.name for tool in known_tools()}
        self.assertEqual(sorted(set(FAMILIES) - names), [])

    def test_the_numbers_are_the_documented_ones(self) -> None:
        self.assertEqual((EXTRA, FLOOR, SMALLEST_STEP), ((0.25, 0.10), 0.1, 0.05))
        self.assertEqual((weight_of("core"), weight_of("auxiliary"), weight_of("project")), (1.0, 0.5, 1.0))


class HintsTableTests(unittest.TestCase):
    """How a next step's hint is picked and fitted to the project (upstream #484)."""

    @staticmethod
    def _sources() -> str:
        package = Path(__file__).resolve().parents[1] / "project_validator"
        return "".join(path.read_text(encoding="utf-8") for path in sorted(package.rglob("*.py")))

    def test_the_advice_words_are_sorted_lower_case_and_without_repeats(self) -> None:
        advice = policy_tables.load("hints")["advice"]
        self.assertEqual(advice, sorted({word.lower() for word in advice}))

    def test_every_placeholder_phrase_and_alternative_is_one_a_hint_names(self) -> None:
        table, sources = policy_tables.load("hints"), self._sources()
        for placeholder, rule in table["placeholders"].items():
            with self.subTest(placeholder=placeholder):
                self.assertIn(placeholder, sources)
                self.assertLessEqual(set(rule), {"glob", "contains", "part"})
        for runner in table["runners"]:
            for phrase, _own in runner["phrases"]:
                with self.subTest(phrase=phrase):
                    self.assertIn(phrase, sources)
        for system in table["alternatives"]:
            with self.subTest(system=system):
                self.assertRegex(sources, rf"[(;] ?{re.escape(system)}: ")


class PlaceholdersTableTests(unittest.TestCase):
    def test_each_list_is_sorted_lower_case_and_without_repeats(self) -> None:
        """What a placeholder runs (upstream #480): the lists are read as sets, so order is only for review."""
        table = policy_tables.load("placeholders")
        self.assertEqual(sorted(table), ["ci", "security_policy", "tests"])
        self.assertEqual(sorted(table["ci"]), ["action_globs", "actions", "programs", "version_queries"])
        self.assertEqual(sorted(table["tests"]), ["cmake_modes"])
        for section in (table["ci"], table["tests"]):
            for name, entries in section.items():
                with self.subTest(name=name):
                    # An option is matched as written (`-V` is not `-v`); every other entry in lower case.
                    expected = set(entries) if name == "version_queries" else {entry.lower() for entry in entries}
                    self.assertEqual(entries, sorted(expected))

    def test_the_security_policy_template_is_githubs_wording(self) -> None:
        """GitHub's SECURITY.md template (upstream #480): one sentence per line, and sample versions in table order."""
        table = policy_tables.load("placeholders")["security_policy"]
        self.assertEqual(sorted(table), ["instructions", "sample_versions"])
        self.assertEqual(table["sample_versions"], ["5.1.x", "5.0.x", "4.0.x", "< 4.0"])
        for instruction in table["instructions"]:
            with self.subTest(instruction=instruction):
                self.assertEqual(instruction, " ".join(instruction.split()))
                self.assertFalse(instruction.endswith("."))


class SecurityContactsTableTests(unittest.TestCase):
    def test_the_written_out_addresses_are_sorted_lower_case_and_without_repeats(self) -> None:
        """Spelled-out email addresses (upstream #454): `@` and `.` words and top-level domains, read as sets."""
        table = policy_tables.load("security_contacts")["written_addresses"]
        self.assertEqual(sorted(table), ["at", "dot", "top_level_domains"])
        for name, entries in table.items():
            with self.subTest(name=name):
                self.assertEqual(entries, sorted({entry.lower() for entry in entries}))
        for name in ("at", "dot"):
            for spelling in table[name]:
                with self.subTest(spelling=spelling):
                    self.assertTrue(spelling.isalpha() or (spelling[1:-1].isalpha() and not spelling[0].isalnum()))


class CommandLinesTableTests(unittest.TestCase):
    def test_each_table_says_how_a_command_line_is_read(self) -> None:
        """How command lines are read (upstream #471): the tables, and the word lists' shapes."""
        table = policy_tables.load("command_lines")
        self.assertEqual(
            sorted(table),
            [
                "all_warnings_off",
                "cargo_install_options_with_a_value",
                "command_starts",
                "filters",
                "global_valued_options",
                "go_module_bounded",
                "meson_setup_options_with_a_value",
                "outside_variables",
                "path_options",
                "pathless_programs",
                "program_lookups",
                "programs_with_subcommands",
                "reports_measured",
                "script_interpreters",
                "script_suffixes",
            ],
        )
        for name in ("go_module_bounded", "program_lookups"):
            with self.subTest(name=name):
                self.assertTrue(all(words and all(isinstance(word, str) for word in words) for words in table[name]))
        starts = table["command_starts"]
        self.assertTrue(starts and all(isinstance(start, str) and start.strip() == start for start in starts))

    def test_each_path_option_entry_names_a_program_and_its_options(self) -> None:
        for entry in policy_tables.load("command_lines")["path_options"]:
            with self.subTest(program=entry["program"]):
                self.assertEqual(sorted(entry), ["options", "program"])
                self.assertTrue(all(option.startswith("-") for option in entry["options"]))

    def test_program_lists_are_sorted_and_variables_are_names(self) -> None:
        """Programs with subcommands (upstream #759); variables of folders outside the checkout."""
        table = policy_tables.load("command_lines")
        self.assertTrue(all(name.isupper() and name.isidentifier() for name in table["outside_variables"]))
        self.assertTrue(all(option.startswith("-") for option in table["meson_setup_options_with_a_value"]))
        programs = table["programs_with_subcommands"]
        self.assertEqual(programs, sorted({program.lower() for program in programs}))
        # Options before a subcommand (#829): of programs with one, each an option.
        valued = table["global_valued_options"]
        self.assertLessEqual(set(valued), set(programs))
        self.assertTrue(all(option.startswith("-") for options in valued.values() for option in options))

    def test_each_filter_entry_counts_its_options_values(self) -> None:
        """A filter program's options, each with how many words it takes (upstream #759)."""
        for name, spec in policy_tables.load("command_lines")["filters"].items():
            with self.subTest(program=name):
                self.assertEqual(set(spec), {"values", "subcommands", "filter_files", "rest_not_paths"})
                values = spec["values"]
                self.assertTrue(all(option.startswith("-") and count in (1, 2) for option, count in values.items()))
                self.assertLessEqual(set(spec["filter_files"]), set(values))
                self.assertTrue(all(option.startswith("-") for option in spec["rest_not_paths"]))


class InertCommandsTableTests(unittest.TestCase):
    PROGRAM_LISTS = ("programs_that_do_nothing", "programs_that_only_fail", "programs_that_build_nothing")

    def test_each_program_list_is_sorted_and_without_repeats(self) -> None:
        table = policy_tables.load("inert_commands")
        for key in self.PROGRAM_LISTS:
            with self.subTest(key=key):
                self.assertTrue(table[key])
                self.assertEqual(table[key], sorted(set(table[key])))

    def test_a_program_is_in_one_list_and_is_no_build(self) -> None:
        table = policy_tables.load("inert_commands")
        listed = [program for key in self.PROGRAM_LISTS for program in table[key]]
        self.assertEqual(len(listed), len(set(listed)))
        self.assertFalse(set(listed) & {build[0] for build in table["builds"]})

    def test_what_builds_nothing_is_what_some_tool_can_do(self) -> None:
        listed = policy_tables.load("inert_commands")["capabilities_that_build_nothing"]
        self.assertEqual(listed, sorted(set(listed)))
        discover()
        self.assertLessEqual(set(listed), {capability for tool in known_tools() for capability in tool.can})


class FixCommitsTableTests(unittest.TestCase):
    """Steps that commit a job's fixes (upstream #728): action names as `action_repository` gives them."""

    def test_each_commit_action_names_its_branch_inputs_and_the_versions_that_pick_the_branch(self) -> None:
        actions = policy_tables.load("fix_commits")["actions"]
        self.assertEqual(list(actions), sorted(actions))
        for name, entry in actions.items():
            with self.subTest(action=name):
                self.assertEqual(name, name.lower())
                self.assertEqual(sorted(entry), ["branch_inputs", "picks_branch"])
                self.assertTrue(entry["branch_inputs"])
                self.assertEqual(entry["branch_inputs"], sorted(set(entry["branch_inputs"])))
                picks = entry["picks_branch"]
                self.assertLessEqual(set(picks), {"from", "before"})
                self.assertLess(0, picks["from"])
                self.assertLess(picks["from"], picks.get("before", picks["from"] + 1))

    def test_an_action_is_in_one_list(self) -> None:
        table = policy_tables.load("fix_commits")
        lists = ("landing_actions", "push_actions", "separate_pull_requests")
        listed = [*table["actions"], *(name for key in lists for name in table[key])]
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual(listed, [name.lower() for name in listed])
        for key in lists:
            with self.subTest(key=key):
                self.assertTrue(table[key])
                self.assertEqual(table[key], sorted(set(table[key])))


class CodeqlLanguagesTableTests(unittest.TestCase):
    """CodeQL's names for the languages it analyses (upstream #733), as its action looks them up: lowercased."""

    def test_each_name_gives_languages_codeql_reads(self) -> None:
        table = policy_tables.load("codeql_languages")
        names = table["names"]
        self.assertEqual(table["init"], table["init"].lower())
        self.assertEqual(list(names), sorted(names))
        for name, languages in names.items():
            with self.subTest(name=name):
                self.assertEqual(name, name.lower())
                self.assertEqual(languages, sorted(set(languages)))
                self.assertLessEqual(set(languages), scanners.CODEQL_LANGUAGES)

    def test_every_language_codeql_reads_has_a_name(self) -> None:
        names = policy_tables.load("codeql_languages")["names"]
        self.assertEqual({language for found in names.values() for language in found}, scanners.CODEQL_LANGUAGES)
        # `actions` analyses workflow files, no language of a profile.
        self.assertEqual(names["actions"], [])


class CiTriggersTableTests(unittest.TestCase):
    def test_merged_branches_and_events_that_check_no_change(self) -> None:
        """#864: the default and release branches (a pattern), and GitHub events and activity that change no code."""
        table = policy_tables.load("ci_triggers")
        self.assertEqual(sorted(table), ["codeless_activity", "conversation_events", "merged_branch"])
        merged = re.compile(table["merged_branch"])
        self.assertTrue(all(map(merged.match, ("main", "release/1.2", "v2", "maint-3"))))
        self.assertFalse(any(map(merged.match, ("feature/x", "fix-1"))))
        for key in ("codeless_activity", "conversation_events"):
            with self.subTest(key=key):
                self.assertEqual(len(table[key]), len(set(table[key])))


class RolesTableTests(unittest.TestCase):
    def test_each_name_is_lower_case_and_tells_a_known_role(self) -> None:
        """policy/roles.toml (#861): names compared in lower case; each role one `facts.roles` knows."""
        from project_validator.facts.roles import ROLE_NAMES

        table = policy_tables.load("roles")
        self.assertEqual(sorted(table), ["directories", "fixtures", "source_roots", "top_level", "words"])
        for group in ("directories", "top_level", "words"):
            for found, names in table[group].items():
                with self.subTest(group=group, role=found):
                    self.assertIn(found, ROLE_NAMES)
                    self.assertEqual(names, [name.lower() for name in names])
        named = [name for names in table["directories"].values() for name in names]
        self.assertEqual(len(named), len(set(named)))


class PgxsTableTests(unittest.TestCase):
    def test_pgxs_names_the_targets_it_defines(self) -> None:
        self.assertIn("installcheck", policy_tables.load("make")["pgxs"]["targets"])


class RetiredCiTableTests(unittest.TestCase):
    def test_each_provider_names_what_it_no_longer_runs_and_why(self) -> None:
        """Retired CI features (upstream #488): sets of lower-case values, each with the finding's reason."""
        table = policy_tables.load("retired_ci")
        self.assertEqual(sorted(table), ["fresh_hours", "shut_down", "stale_after_days", "travis"])
        self.assertGreater(table["stale_after_days"] * 24, table["fresh_hours"])
        travis = table["travis"]
        self.assertEqual(sorted(travis), ["dist", "dist_why", "os", "os_why", "unproven"])
        for key in ("dist", "os"):
            with self.subTest(key=key):
                self.assertEqual(travis[key], sorted({value.lower() for value in travis[key]}))
                self.assertTrue(travis[f"{key}_why"])

    def test_each_service_that_shut_down_says_when_and_what_it_left(self) -> None:
        """#716: a name, when it shut down, its files, its badges, and the provider a live host still reads, if any."""
        providers = {provider.name for provider in discover().providers}
        for service in policy_tables.load("retired_ci")["shut_down"]:
            with self.subTest(service=service["name"]):
                self.assertEqual(sorted({*service, "provider"}), ["badge", "files", "name", "provider", "when"])
                self.assertRegex(service["when"], r"^shut down in [A-Z][a-z]+ \d{4}$")
                self.assertTrue(re.compile(service["badge"]).search(f"https://{service['name'].lower()}/o/r"))
                if "provider" in service:
                    self.assertIn(service["provider"], providers)


class RunnerEnvironmentTableTests(unittest.TestCase):
    def test_each_provider_gives_text_values_and_names_by_known_os(self) -> None:
        """What a provider's jobs always hold (#589), and what they hold by the runner's OS (upstream #766)."""
        providers = {provider.name for provider in discover().providers}
        for name, table in policy_tables.load("runner_environment")["providers"].items():
            with self.subTest(provider=name):
                self.assertIn(name, providers)
                self.assertLessEqual(set(table), {"values", "by_os"})
                self.assertTrue(all(isinstance(value, str) and value for value in table["values"].values()))
                for by_os in table.get("by_os", {}).values():
                    self.assertLessEqual(set(by_os), set(conditions.DIMENSIONS["platforms"]))
                    self.assertTrue(all(isinstance(value, str) and value for value in by_os.values()))

    def test_github_names_the_three_hosted_systems(self) -> None:
        github = policy_tables.load("runner_environment")["providers"]["GitHub Actions"]
        self.assertEqual(github["by_os"], {"RUNNER_OS": {"linux": "Linux", "windows": "Windows", "macos": "macOS"}})


class CommentsTableTests(unittest.TestCase):
    def test_each_entry_lists_its_languages_and_the_patterns_of_their_comments(self) -> None:
        """#711: sorted languages, and regular expressions for what starts a line comment and bounds a block one."""
        for entry in policy_tables.load("comments")["comments"]:
            with self.subTest(languages=entry["languages"]):
                self.assertEqual(sorted(entry), ["block", "languages", "line"])
                self.assertEqual(entry["languages"], sorted(set(entry["languages"])))
                self.assertTrue(entry["line"])
                for pattern in (*entry["line"], *(bound for pair in entry["block"] for bound in pair)):
                    re.compile(pattern)
                self.assertEqual({len(pair) for pair in entry["block"]} - {2}, set())

    def test_each_string_entry_lists_languages_whose_comments_are_listed_and_their_literals(self) -> None:
        """#969: sorted languages, each once, with comments to match first; regular expressions for whole literals."""
        table = policy_tables.load("comments")
        commented = {language for entry in table["comments"] for language in entry["languages"]}
        listed = [language for entry in table["strings"] for language in entry["languages"]]
        self.assertEqual(sorted(listed), sorted(set(listed) & commented))
        for entry in table["strings"]:
            self.assertEqual(sorted(entry), ["languages", "literals"], entry)
            self.assertEqual(entry["languages"], sorted(set(entry["languages"])))
            re.compile("|".join(f"(?:{found})" for found in entry["literals"]))

    def test_each_run_lists_its_languages_and_what_starts_its_lines(self) -> None:
        """#711: what may stand between a reason's comment and its suppression, for languages whose comments are
        listed, each once."""
        table = policy_tables.load("comments")
        commented = {language for entry in table["comments"] for language in entry["languages"]}
        listed = [language for entry in table["runs"] for language in entry["languages"]]
        self.assertEqual(sorted(listed), sorted(set(listed) & commented))
        for entry in table["runs"]:
            with self.subTest(languages=entry["languages"]):
                self.assertEqual(sorted(entry), ["languages", "starts"])
                self.assertEqual(entry["languages"], sorted(set(entry["languages"])))
                self.assertTrue(entry["starts"])
                for pattern in entry["starts"]:
                    re.compile(pattern)


class CompiledSourcesTableTests(unittest.TestCase):
    def test_the_suffixes_and_checks_are_sorted_and_without_repeats(self) -> None:
        """#717: lower-case suffixes with their dot, and the names of checks that exist."""
        table = policy_tables.load("compiled_sources")
        self.assertEqual(sorted(table), ["checks", "not_native", "suffixes"])
        self.assertEqual(table["suffixes"], sorted({suffix.lower() for suffix in table["suffixes"]}))
        self.assertEqual({suffix[:1] for suffix in table["suffixes"]}, {"."})
        self.assertEqual(table["checks"], sorted(set(table["checks"])))
        self.assertLessEqual(set(table["checks"]), {check.name for check in discover().checks})

    def test_the_build_systems_that_compile_no_c_are_ones_that_name_no_language(self) -> None:
        """#717: only a build system whose files name no language needs saying that it compiles no C or C++."""
        table = policy_tables.load("compiled_sources")
        unnamed = {system.name for system in build_systems() if not system.languages}
        self.assertEqual(table["not_native"], sorted(set(table["not_native"])))
        self.assertLessEqual(set(table["not_native"]), unnamed)


class TemplatesTableTests(unittest.TestCase):
    def test_the_words_and_openers_are_sorted_and_without_repeats(self) -> None:
        """Template markers (upstream #473): name words are lower case; openers match at line start, so no spaces."""
        table = policy_tables.load("templates")
        self.assertEqual(
            (sorted(table), sorted(table["names"]), sorted(table["blocks"])),
            (["blocks", "names"], ["words"], ["openers"]),
        )
        self.assertEqual(table["names"]["words"], sorted({word.lower() for word in table["names"]["words"]}))
        self.assertEqual(table["blocks"]["openers"], sorted(set(table["blocks"]["openers"])))
        for opener in table["blocks"]["openers"]:
            with self.subTest(opener=opener):
                self.assertEqual(opener, "".join(opener.split()))


class TestsTableTests(unittest.TestCase):
    def test_the_option_words_are_lower_case_sorted_and_without_repeats(self) -> None:
        """Options that ask a built executable to run its tests (upstream #482) are matched in lower case."""
        table = policy_tables.load("tests")
        self.assertEqual(
            (sorted(table), sorted(table["test_executables"])),
            (["discover_below", "test_declarations", "test_executables"], ["option_words"]),
        )
        words = table["test_executables"]["option_words"]
        self.assertEqual(words, sorted({word.lower() for word in words}))


class TestDeclarationsTableTests(unittest.TestCase):
    def test_each_framework_names_its_languages_and_a_declaration_that_compiles(self) -> None:
        """How each framework declares a test (upstream #583): a regular expression, or Python's own parser."""
        for found in policy_tables.load("tests")["test_declarations"]:
            with self.subTest(framework=found["framework"]):
                self.assertTrue(found["languages"])
                self.assertEqual(found["languages"], sorted(set(found["languages"]), key=found["languages"].index))
                self.assertTrue(found.get("python") or re.compile(found["declaration"]))


# Each limit in policy/limits.toml, as its reader holds it.
_LIMITS_USED = {
    "conditions": {
        "most_nodes": conditions.MOST_NODES,
        "most_disjuncts": conditions.MOST_DISJUNCTS,
        "most_choices": conditions.MOST_CHOICES,
        "most_written": expansion.MOST_WRITTEN,
    },
    "nesting": {
        "cmake": limits.CMAKE_NESTING.most,
        "gitlab_includes": limits.GITLAB_INCLUDES.most,
        "gitlab_extends": limits.GITLAB_EXTENDS.most,
        "gitlab_references": limits.GITLAB_REFERENCES.most,
        "bazelrc_imports": limits.BAZELRC_IMPORTS.most,
        "azure_templates": limits.AZURE_TEMPLATES.most,
        "make_includes": limits.MAKE_INCLUDES.most,
        "reusable_workflows": limits.REUSABLE_WORKFLOWS.most,
        "composite_actions": limits.COMPOSITE_ACTIONS.most,
        "tsconfig_extends": limits.TSCONFIG_EXTENDS.most,
        "github_expression": limits.GITHUB_EXPRESSION_NESTING.most,
        "shell_substitutions": limits.SHELL_NESTING.most,
        "shell_compounds": limits.SHELL_COMPOUNDS.most,
        "shell_quoting": limits.SHELL_QUOTING.most,
        "json": limits.JSON_NESTING.most,
    },
    "cmake": {
        "most_iterations": cmake_evaluation.MOST_ITERATIONS,
        "most_commands": cmake_evaluation.MOST_COMMANDS,
        "most_calls": cmake_evaluation.MOST_CALLS,
        "most_values": cmake_values.MOST_VALUES,
    },
    "meson": {
        "most_iterations": meson_evaluation.MOST_ITERATIONS,
        "most_statements": meson_evaluation.MOST_STATEMENTS,
    },
    "files": {
        "most_bytes": core.DEFAULT_MAX_FILE_SIZE,
        "most_parsed_bytes": wellformed.MAX_SIZE,
        "most_decompressed": file_formats.MAX_DECOMPRESSED,
        "license_head": licenses.HEAD_SIZE,
    },
    "yaml": {"deepest_place": yaml_support._DEEPEST_PLACE, "most_places": yaml_support._MOST_PLACES},
    "autoconf": {"most_defined_calls": configure.MOST_DEFINED_CALLS},
    "automake": {"most_references": automake._MOST_REFERENCES},
    "shell": {
        "most_values": shell_values.MOST_VALUES,
        "loop_passes": shell_values._PASSES,
        "function_calls": shell_values._CALLS,
    },
}


class LimitsTableTests(unittest.TestCase):
    def test_each_limit_is_the_one_its_reader_uses(self) -> None:
        """Every reader limit is in the table, a positive integer, and the one its reader uses (upstream #469, #470)."""
        table = policy_tables.load("limits")
        self.assertEqual(table, _LIMITS_USED)
        for section, values in table.items():
            for name, value in values.items():
                with self.subTest(limit=f"{section}.{name}"):
                    self.assertIsInstance(value, int)
                    self.assertGreater(value, 0)
        self.assertGreater(shell_values.MOST_VALUES, 1)


if __name__ == "__main__":
    unittest.main()
