"""What a project turns off in its tools (upstream #295): diagnostics its configuration disables (kind, scope, whether
a comment says why) and in-code suppressions, counted per file and tool."""

from __future__ import annotations

import re
import unittest
from collections.abc import Mapping

from project_validator import policy_tables
from project_validator.facts.suppressions import (
    BLANKET,
    FILE,
    GLOBAL,
    KEY,
    STYLISTIC,
    Disabled,
    Marker,
    Suppressions,
    diagnostics,
    known_markers,
    suppression_facts,
)
from tests.support import github_job, make_context, project_facts, temp_project


def _disabled(files: Mapping[str, str]) -> list[tuple[str, str, str, str, bool]]:
    found = project_facts(files).of(Disabled)
    return [(fact.tool, fact.diagnostic, fact.kind, fact.scope, fact.justified) for fact in found]


def _suppressions(files: Mapping[str, str]) -> dict[tuple[str, str], tuple[int, int, bool]]:
    found = project_facts(files).of(Suppressions)
    return {(fact.origin.path, fact.tool): (fact.count, fact.justified, fact.blanket) for fact in found}


class CommandLineChecksTests(unittest.TestCase):
    """Checks a clang-tidy command line turns off are turned off, as a .clang-tidy's are (upstream #792)."""

    def test_checks_turned_off_on_the_command_line(self) -> None:
        files = {"main.cpp": "int main() {}\n", **github_job("x", "clang-tidy -checks='*,-bugprone-*' main.cpp")}
        self.assertEqual(_disabled(files), [("clang-tidy", "bugprone-*", KEY, GLOBAL, False)])
        config = github_job("x", "clang-tidy --config='{Checks: \"-*,cert-*,-cert-err58-cpp\"}' main.cpp")
        self.assertEqual([found[1] for found in _disabled({"main.cpp": "", **config})], ["cert-err58-cpp"])

    def _checks(self, line: str) -> list[str]:
        return [found[1] for found in _disabled({"main.cpp": "", **github_job("x", line)})]

    def test_the_long_option_and_only_options_before_the_compiler_s(self) -> None:
        self.assertEqual(self._checks("clang-tidy --checks='*,-bugprone-*' main.cpp"), ["bugprone-*"])
        self.assertEqual(self._checks("clang-tidy -checks='*,-bugprone-*' main.cpp -- -checks=-cert-*"), ["bugprone-*"])

    def test_checks_on_the_command_line_are_added_to_a_config_s(self) -> None:
        config = "clang-tidy --config='{Checks: \"-*,cert-*,-cert-err58-cpp\"}' -checks=-cert-dcl21-cpp main.cpp"
        self.assertEqual(self._checks(config), ["cert-err58-cpp", "cert-dcl21-cpp"])
        # A config's `-*` turns off nothing the command line turns back on.
        for config in ('{Checks: "-*"}', '{CheckOptions: {a.B: 1}, Checks: "-*"}'):
            with self.subTest(config=config):
                self.assertEqual(self._checks(f"clang-tidy --config='{config}' -checks=cert-* main.cpp"), [])


class DisabledTests(unittest.TestCase):
    def test_clang_tidy_checks_turned_off(self) -> None:
        files = {
            "main.cpp": "int main() {}\n",
            ".clang-tidy": "Checks: '-*,bugprone-*,-bugprone-easily-swappable-parameters,-readability-magic-numbers'\n",
        }
        self.assertEqual(
            _disabled(files),
            [
                ("clang-tidy", "bugprone-easily-swappable-parameters", KEY, GLOBAL, False),
                ("clang-tidy", "readability-magic-numbers", STYLISTIC, GLOBAL, False),
            ],
        )
        everything = {**files, ".clang-tidy": "Checks: 'bugprone-*,-*'\n"}
        self.assertEqual(_disabled(everything), [("clang-tidy", "*", BLANKET, GLOBAL, False)])
        # `-*` followed only by checks turned off turns off everything.
        nothing_on = {**files, ".clang-tidy": "Checks: '-*,-bugprone-x'\n"}
        self.assertEqual(_disabled(nothing_on)[0], ("clang-tidy", "*", BLANKET, GLOBAL, False))

    def test_clang_tidy_checks_against_memory_bugs_are_key(self) -> None:
        memory = "-cppcoreguidelines-pro-bounds-pointer-arithmetic,-cppcoreguidelines-pro-type-reinterpret-cast"
        memory += ",-cppcoreguidelines-pro-type-union-access,-hicpp-no-array-decay,-hicpp-signed-bitwise"
        memory += ",-cppcoreguidelines-pro-type-vararg"
        self.assertEqual(
            [
                (found[1], found[2])
                for found in _disabled({"main.cpp": "int main() {}\n", ".clang-tidy": f"Checks: '*,{memory}'\n"})
            ],
            [
                ("cppcoreguidelines-pro-bounds-pointer-arithmetic", KEY),  # the checks against memory bugs
                ("cppcoreguidelines-pro-type-reinterpret-cast", KEY),
                ("cppcoreguidelines-pro-type-union-access", KEY),
                ("hicpp-no-array-decay", KEY),
                ("hicpp-signed-bitwise", KEY),
                ("cppcoreguidelines-pro-type-vararg", STYLISTIC),
            ],
        )

    def test_a_nested_clang_tidy_turns_checks_off_for_every_file_below_it(self) -> None:
        found = project_facts({"src/a.cpp": "", "src/.clang-tidy": "Checks: '*,-cert-*'\n"}).of(Disabled)
        self.assertEqual([(fact.diagnostic, fact.scope, fact.glob) for fact in found], [("cert-*", FILE, "**")])

    def test_clang_tidys_checks_against_undefined_behaviour_say_what_they_guard_against(self) -> None:
        checks = (
            *("cppcoreguidelines-pro-bounds-pointer-arithmetic", "cppcoreguidelines-pro-type-reinterpret-cast"),
            *("cppcoreguidelines-pro-type-union-access", "hicpp-no-array-decay", "hicpp-signed-bitwise"),
        )
        listed = ",".join(f"-{check}" for check in (*checks, "bugprone-use-after-move", "readability-magic-numbers"))
        files = {"main.cpp": "int main() {}\n", ".clang-tidy": f"Checks: '*,{listed}'\n"}
        found = {fact.diagnostic: fact.why for fact in project_facts(files).of(Disabled)}
        guards = "it guards against undefined behaviour: "
        self.assertEqual(
            found,
            {
                checks[0]: guards + "reads and writes out of bounds",
                checks[1]: guards + "accesses that break the strict aliasing rule",
                checks[2]: guards + "reads of a union's inactive member",
                checks[3]: guards
                + "arrays decayed to pointers, which lose their length and invite out-of-bounds access",
                checks[4]: guards + "shifts of negative numbers or into the sign bit (undefined before C++20)",
                "bugprone-use-after-move": "",
                "readability-magic-numbers": "",
            },
        )

    def test_a_comment_naming_a_glob_justifies_each_check_it_covers(self) -> None:
        # A comment block above the checks says why (nlohmann/json's .clang-tidy).
        files = {
            "main.cpp": "int main() {}\n",
            ".clang-tidy": (
                "# Constructs the library needs on purpose:\n"
                "#   cppcoreguidelines-pro-bounds-* (parsers, serializers)\n"
                "\n"
                "Checks: '*,-cppcoreguidelines-pro-bounds-pointer-arithmetic,-cppcoreguidelines-pro-type-vararg'\n"
            ),
        }
        self.assertEqual(
            [(found[1], found[4]) for found in _disabled(files)],
            [("cppcoreguidelines-pro-bounds-pointer-arithmetic", True), ("cppcoreguidelines-pro-type-vararg", False)],
        )

    def test_ruff_ignores_globally_and_per_file_and_a_comment_justifies_one(self) -> None:
        pyproject = (
            "[project]\nname = 'app'\n[tool.ruff.lint]\n"
            'ignore = [\n  "E501",  # long URLs in docstrings\n  "B008",\n]\n'
            '[tool.ruff.lint.per-file-ignores]\n"tests/*" = ["S101"]\n'
        )
        found = _disabled({"pyproject.toml": pyproject, "app.py": ""})
        self.assertEqual(
            found,
            [
                ("ruff check", "E501", STYLISTIC, GLOBAL, True),
                ("ruff check", "B008", KEY, GLOBAL, False),
                ("ruff check", "S101", KEY, FILE, False),
            ],
        )
        self.assertIn(("ruff check", "ALL", BLANKET, GLOBAL, False), _disabled({"ruff.toml": 'ignore = ["ALL"]\n'}))

    def test_a_per_file_entry_keeps_its_glob(self) -> None:
        files = {
            "app.py": "",
            "ruff.toml": '[lint.per-file-ignores]\n"tests/*.py" = ["S101"]\n',
            ".flake8": "[flake8]\nper-file-ignores =\n    test_*.py: S101\n",
        }
        found = {(fact.tool, fact.glob) for fact in project_facts(files).of(Disabled)}
        self.assertEqual(found, {("ruff check", "tests/*.py"), ("flake8", "test_*.py")})

    def test_flake8_pylint_and_mypy(self) -> None:
        files = {
            "app.py": "",
            ".flake8": "[flake8]\nextend-ignore = E203, W503\nper-file-ignores =\n    tests/*: S101\n",
            "mypy.ini": "[mypy]\ndisable_error_code = import-untyped\nignore_errors = True\n",
            ".pylintrc": "[MESSAGES CONTROL]\ndisable = all\n",
        }
        found = _disabled(files)
        for expected in (
            ("flake8", "E203", STYLISTIC, GLOBAL, False),
            ("flake8", "S101", KEY, FILE, False),
            ("mypy", "import-untyped", KEY, GLOBAL, False),
            ("mypy", "ignore_errors", BLANKET, GLOBAL, False),
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, found)

    def test_mypy_s_ignore_errors_in_any_boolean_spelling(self) -> None:
        """mypy reads INI booleans as configparser does: `1`, `yes` and `on` are true too (#913)."""
        for value, off in (("1", True), ("yes", True), ("on", True), ("False", False), ("0", False)):
            with self.subTest(value=value):
                found = _disabled({"app.py": "", "mypy.ini": f"[mypy]\nignore_errors = {value}\n"})
                self.assertEqual(("mypy", "ignore_errors", BLANKET, GLOBAL, False) in found, off)

    def test_typescripts_strict_flags_turned_off(self) -> None:
        files = {
            "package.json": '{"name": "a", "main": "index.ts"}',
            "index.ts": "",
            "tsconfig.json": '{"compilerOptions": {"strict": true, "strictNullChecks": false, "noImplicitAny": true}}',
        }
        self.assertEqual(_disabled(files), [("tsc", "strictNullChecks", KEY, GLOBAL, False)])

    def test_clippy_lints_allowed(self) -> None:
        files = {
            "Cargo.toml": '[package]\nname = "a"\n[lints.clippy]\nunwrap_used = "allow"\nmodule_name_repetitions = '
            '{ level = "allow", priority = 1 }\npedantic = "warn"\n',
            "src/lib.rs": "",
        }
        found = _disabled(files)
        self.assertIn(("clippy", "unwrap_used", KEY, GLOBAL, False), found)
        self.assertIn(("clippy", "module_name_repetitions", STYLISTIC, GLOBAL, False), found)
        self.assertNotIn("pedantic", [fact[1] for fact in found])

    def test_what_cargo_mutants_keeps_from_mutation(self) -> None:
        mutants = (
            '# Debug output is not behaviour.\nexclude_re = ["impl Debug"]\nexclude_globs = ["src/generated/*.rs"]\n'
        )
        files = {"Cargo.toml": '[package]\nname = "a"\n', "src/lib.rs": "", ".cargo/mutants.toml": mutants}
        self.assertEqual(
            _disabled(files),
            [
                ("cargo-mutants", "impl Debug", KEY, FILE, True),
                ("cargo-mutants", "src/generated/*.rs", KEY, FILE, False),
            ],
        )

    def test_what_pit_keeps_from_mutation(self) -> None:
        pom = (
            "<project><build><plugins><plugin><artifactId>pitest-maven</artifactId><configuration>\n"
            "<excludedMethods>\n<param>hashCode</param> <!-- equal objects, equal hashes either way -->\n"
            "</excludedMethods>\n<excludedClasses><param>com.x.Generated*</param></excludedClasses>\n"
            "</configuration></plugin></plugins></build></project>\n"
        )
        gradle = "pitest {\n    excludedMethods = ['toString']\n}\n"
        for name, text, expected in (
            ("pom.xml", pom, [("PIT", "hashCode", KEY, FILE, True), ("PIT", "com.x.Generated*", KEY, FILE, False)]),
            ("build.gradle", gradle, [("PIT", "toString", KEY, FILE, False)]),
        ):
            with self.subTest(name):
                found = [fact for fact in _disabled({name: text, "src/main/java/A.java": ""}) if fact[0] == "PIT"]
                self.assertEqual(found, expected)

    def test_workspace_clippy_lints_apply_in_the_crates_that_opt_in(self) -> None:
        """An allow in `[workspace.lints.clippy]` turns the lint off only in crates that inherit it (#589)."""
        workspace = '[workspace]\nmembers = ["a"]\n[workspace.lints.clippy]\nunwrap_used = "allow"\n'
        crate = '[package]\nname = "a"\n'
        for manifest, found in ((crate, []), (f"{crate}[lints]\nworkspace = true\n", ["unwrap_used"])):
            with self.subTest(manifest=manifest):
                files = {"Cargo.toml": workspace, "a/Cargo.toml": manifest, "a/src/lib.rs": ""}
                self.assertEqual([fact[1] for fact in _disabled(files) if fact[0] == "clippy"], found)

    def test_only_the_codes_of_bug_finding_plugins_are_key(self) -> None:
        """Bug-finding plugins' codes (S101, F401, B008) are key; others (SIM102, FLY002, BLE001) are not."""
        ruff = {"ruff.toml": 'ignore = ["S101", "SIM102", "F401", "FLY002", "B008", "BLE001", "B"]\n', "app.py": ""}
        kinds = {diagnostic: kind for _, diagnostic, kind, _, _ in _disabled(ruff)}
        self.assertEqual(
            kinds,
            {
                "S101": KEY,
                "SIM102": STYLISTIC,
                "F401": KEY,
                "FLY002": STYLISTIC,
                "B008": KEY,
                "BLE001": STYLISTIC,
                "B": KEY,
            },
        )

    def test_only_clippys_correctness_lints_are_key(self) -> None:
        files = {
            "Cargo.toml": '[package]\nname = "a"\n[lints.clippy]\nmap_unwrap_or = "allow"\n'
            'missing_panics_doc = "allow"\ncast_possible_truncation = "allow"\ncorrectness = "allow"\n'
            'unwrap_used = "allow"\n',
            "src/lib.rs": "",
        }
        kinds = {diagnostic: kind for _, diagnostic, kind, _, _ in _disabled(files)}
        self.assertEqual(
            kinds,
            {
                "map_unwrap_or": STYLISTIC,
                "missing_panics_doc": STYLISTIC,
                "cast_possible_truncation": STYLISTIC,
                "correctness": KEY,
                "unwrap_used": KEY,
            },
        )

    def test_a_w_is_a_compilers_only_on_a_compilers_command_line(self) -> None:
        files = {"main.go": "", **github_job("ubuntu-latest", 'go build -ldflags "-s -w" .', "grep -w main main.go")}
        self.assertEqual(_disabled(files), [])

    def test_a_compiler_given_by_a_variable_is_read_with_its_value(self) -> None:
        """`$CC -w` with `CC=gcc` turns warnings off (#843)."""
        files = {"main.c": "", **github_job("ubuntu-latest", "echo start", "CC=gcc\n$CC -w main.c")}
        self.assertEqual(_disabled(files), [("compiler", "-w", BLANKET, GLOBAL, False)])
        [found] = project_facts(files).of(Disabled)
        self.assertEqual(found.origin.path, ".github/workflows/ci.yml")

    def test_every_spelling_of_all_warnings_off(self) -> None:
        """MSVC's `-W0` as well as `/W0`, `/w` and `-w`: one policy list with flags.py (#862)."""
        for word in ("-w", "-W0", "/w", "/W0"):
            with self.subTest(word=word):
                files = {"main.c": "", **github_job("windows-latest", f"cl {word} main.c")}
                self.assertEqual(_disabled(files), [("compiler", word, BLANKET, GLOBAL, False)])

    def test_compiler_warnings_turned_off_on_a_command_line(self) -> None:
        files = {
            "main.c": "",
            **github_job("ubuntu-latest", "gcc -Wall -Wno-conversion -Wno-unused-parameter -w main.c"),
        }
        self.assertEqual(
            _disabled(files),
            [
                ("compiler", "-Wno-conversion", KEY, GLOBAL, False),
                ("compiler", "-Wno-unused-parameter", STYLISTIC, GLOBAL, False),
                ("compiler", "-w", BLANKET, GLOBAL, False),
            ],
        )


def _marked(source: str, marker: Marker) -> list[Suppressions]:
    """What `marker`, of a tool no profile knows, finds in a Lua file."""
    with temp_project({"app.lua": source}) as root:
        context = make_context(root)
        return list(suppression_facts(context.project, context.facts, [marker]))


class SuppressionTests(unittest.TestCase):
    def test_vendored_code_s_suppressions_are_not_read(self) -> None:
        """Vendored code has no lines (#712): its markers are none of the project's."""
        files = {"app.py": "x = 1  # noqa: E501\n", "third_party/lib/b.py": "y = 2  # noqa: E501\n"}
        self.assertEqual({path for path, _ in _suppressions(files)}, {"app.py"})

    def test_inline_suppressions_are_counted_per_file_and_tool_with_those_that_say_why(self) -> None:
        files = {
            "app.py": (
                "import os  # noqa: F401\n"
                "x = 1  # noqa: E501 - a long URL\n"
                "y = f()  # type: ignore[no-untyped-call]\n"
                "z = 2  # pylint: disable=invalid-name\n"
            ),
            "lib.cpp": "int f(); // NOLINT(bugprone-x): the API takes ownership\nint g(); // NOLINT\n",
            "src/lib.rs": "#![allow(warnings)]\n#[allow(clippy::unwrap_used)] // checked above\nfn f() {}\n",
            "index.ts": "// @ts-ignore\nconst a = 1; // eslint-disable-line no-console -- logging is the point\n",
            "package.json": '{"name": "a", "main": "index.ts"}',
            "Cargo.toml": '[package]\nname = "a"\n',
        }
        found = _suppressions(files)
        self.assertEqual(found[("app.py", "ruff check")], (2, 1, False))
        self.assertEqual(found[("app.py", "flake8")], (2, 1, False))
        self.assertEqual(found[("app.py", "mypy")], (1, 0, False))
        self.assertEqual(found[("app.py", "pylint")], (1, 0, False))
        self.assertEqual(found[("lib.cpp", "clang-tidy")], (2, 1, False))
        self.assertEqual(found[("src/lib.rs", "clippy")], (2, 1, True))
        self.assertEqual(found[("index.ts", "tsc")], (1, 0, False))
        self.assertEqual(found[("index.ts", "eslint")], (1, 1, False))

    def test_each_suppression_names_its_rules_and_whether_they_find_bugs(self) -> None:
        files = {
            "app.py": "import os  # noqa: F401\nx = 1  # noqa: E501\ny = 2  # noqa\nz = 3  # noqa: E501, B008\n",
            "lib.cpp": (
                '#pragma GCC diagnostic ignored "-Wconversion"\n'
                '#pragma GCC diagnostic ignored "-Wunused-parameter"\n'
                "int f(); // NOLINT(readability-magic-numbers, bugprone-x)\n"
                "int g(); // NOLINTNEXTLINE(readability-identifier-naming)\n"
            ),
            "src/lib.rs": "#[allow(clippy::unwrap_used)]\n#[allow(clippy::doc_markdown)]\nfn f() {}\n",
            "Cargo.toml": '[package]\nname = "a"\n',
        }
        found = {(fact.origin.path, fact.tool): fact.found for fact in project_facts(files).of(Suppressions)}

        def said(path: str, tool: str) -> list[tuple[tuple[str, ...], str]]:
            return [(each.rules, each.kind) for each in found[path, tool]]

        self.assertEqual(
            said("app.py", "ruff check"),
            [(("F401",), KEY), (("E501",), STYLISTIC), ((), KEY), (("E501", "B008"), KEY)],
        )
        self.assertEqual(said("lib.cpp", "compiler"), [(("conversion",), KEY), (("unused-parameter",), STYLISTIC)])
        self.assertEqual(
            said("lib.cpp", "clang-tidy"),
            [(("readability-magic-numbers", "bugprone-x"), KEY), (("readability-identifier-naming",), STYLISTIC)],
        )
        self.assertEqual(said("src/lib.rs", "clippy"), [(("unwrap_used",), KEY), (("doc_markdown",), STYLISTIC)])

    def test_msvc_pragmas_name_their_warnings(self) -> None:
        """EnergyPlus: `#pragma warning(disable : 4244)` names warning 4244, with or without a reason."""
        files = {"lib.cpp": "#pragma warning(disable : 4723)\n#pragma warning(disable: 4244 4267) // narrowing ok\n"}
        found = {(fact.origin.path, fact.tool): fact.found for fact in project_facts(files).of(Suppressions)}
        said = [(each.rules, each.justified) for each in found["lib.cpp", "compiler"]]
        self.assertEqual(said, [(("4723",), False), (("4244", "4267"), True)])

    def test_csharp_pragmas_kotlin_suppress_and_rust_cfg_attr_allow_name_their_rules(self) -> None:
        """C#'s `#pragma warning disable`, Kotlin's `@Suppress` and Rust's `#[cfg_attr(…, allow(…))]` (#821)."""
        files = {
            "src/A.cs": "#pragma warning disable CS0168, CS0219 // generated\n#pragma warning disable\nclass A {}\n",
            "src/A.kt": '@file:Suppress("MagicNumber")\n@Suppress("UNUSED_VARIABLE") // kept for the API\nfun f() {}\n',
            "src/lib.rs": "#[cfg_attr(not(test), allow(clippy::unwrap_used))]\nfn f() {}\n",
            "Cargo.toml": '[package]\nname = "a"\n',
        }
        found = {(fact.origin.path, fact.tool): fact.found for fact in project_facts(files).of(Suppressions)}
        said = {key: [(each.rules, each.justified) for each in value] for key, value in found.items()}
        self.assertEqual(said[("src/A.cs", "compiler")], [(("CS0168", "CS0219"), True), ((), False)])
        self.assertEqual(said[("src/A.kt", "detekt")], [(("MagicNumber",), False), (("UNUSED_VARIABLE",), True)])
        self.assertEqual(said[("src/lib.rs", "clippy")], [(("unwrap_used",), False)])

    def test_a_tool_the_policy_does_not_classify_finds_bugs_with_every_rule(self) -> None:
        files = {"src/A.java": '@SuppressWarnings("unused")\nclass A {}\n', "pom.xml": "<project/>\n"}
        found = [fact for fact in project_facts(files).of(Suppressions) if fact.tool == "Error Prone"]
        self.assertEqual([(each.rules, each.kind) for fact in found for each in fact.found], [(("unused",), KEY)])

    def test_which_rules_of_eslint_golangci_lint_and_rubocop_find_bugs(self) -> None:
        for tool, key, lint in (
            (
                "eslint",
                ("no-undef", "@typescript-eslint/no-floating-promises", "react-hooks/rules-of-hooks"),
                ("no-console", "max-len"),
            ),
            ("golangci-lint", ("errcheck", "gosec", "staticcheck"), ("lll", "funlen", "gofmt")),
            ("RuboCop", ("Lint/UselessAssignment", "Security/Eval"), ("Style/StringLiterals", "Metrics/MethodLength")),
        ):
            with self.subTest(tool=tool):
                self.assertEqual({diagnostics(tool).kind(rule) for rule in key}, {KEY})
                self.assertEqual({diagnostics(tool).kind(rule) for rule in lint}, {STYLISTIC})

    def test_an_attribute_s_own_reason_is_none_of_its_rules(self) -> None:
        files = {
            "src/lib.rs": '#[allow(clippy::unwrap_used, reason = "checked above")]\nfn f() {}\n',
            "Cargo.toml": '[package]\nname = "a"\n',
        }
        found = [each for fact in project_facts(files).of(Suppressions) for each in fact.found]
        self.assertEqual([(each.rules, each.reason) for each in found], [(("unwrap_used",), "checked above")])

    def test_a_suppression_names_the_tool_it_silences(self) -> None:
        """Rust's `#[allow]` silences clippy's lints, and rustc's when it names none of clippy's."""
        files = {
            "src/lib.rs": "#[allow(clippy::unwrap_used)]\nfn f() {}\n#[allow(dead_code)]\nfn g() {}\n",
            "Cargo.toml": '[package]\nname = "a"\n',
        }
        found = [each for fact in project_facts(files).of(Suppressions) for each in fact.found]
        self.assertEqual([(each.line, each.tool) for each in found], [(1, "clippy"), (3, "rustc")])

    def test_a_mixed_allow_is_one_suppression_per_tool(self) -> None:
        files = {
            "src/lib.rs": "#[allow(unused_variables, clippy::all, clippy::unwrap_used)]\nfn f() {}\n",
            "Cargo.toml": '[package]\nname = "a"\n',
        }
        found = [each for fact in project_facts(files).of(Suppressions) for each in fact.found]
        self.assertEqual(
            [(each.tool, each.rules, each.kind, each.line) for each in found],
            [("clippy", ("all", "unwrap_used"), KEY, 1), ("rustc", ("unused_variables",), KEY, 1)],
        )

    def test_codes_without_a_prefix_stay_the_marker_s_with_no_other_tool(self) -> None:
        files = {"main.cpp": "#pragma warning(disable : 4244 4267)\nint main() {}\n"}
        found = [each for fact in project_facts(files).of(Suppressions) for each in fact.found]
        self.assertEqual([(each.tool, each.rules) for each in found], [("compiler", ("4244", "4267"))])

    def test_an_unprefixed_allow_is_of_rustc_s_kind(self) -> None:
        """rustc has no table in policy/diagnostics.toml: its lints all find bugs, though clippy's table calls
        `unused_must_use` stylistic (#898)."""
        files = {"src/lib.rs": "#[allow(unused_must_use)]\nfn f() {}\n", "Cargo.toml": '[package]\nname = "a"\n'}
        found = [each for fact in project_facts(files).of(Suppressions) for each in fact.found]
        self.assertEqual([(each.tool, each.kind) for each in found], [("rustc", KEY)])

    def test_a_marker_of_whole_files_only_finds_no_line(self) -> None:
        marker = Marker(tool="luacheck", languages=frozenset({"Lua"}), blanket=re.compile(r"luacheck:\s*ignore"))
        found = _marked("-- luacheck: ignore\nx = 1\n", marker)
        self.assertEqual([(fact.tool, fact.found, fact.blanket) for fact in found], [("luacheck", (), True)])

    def test_tests_count_and_test_data_does_not(self) -> None:
        """Tests are judged as the product's code is (#712); test data is not the project's code."""
        files = {
            "app.py": "",
            "tests/test_app.py": "import os  # noqa: F401\n",
            "tests/fixtures/x.py": "import os  # noqa\n",
        }
        self.assertEqual({path for path, _ in _suppressions(files)}, {"tests/test_app.py"})

    def test_a_file_turned_off_whole(self) -> None:
        found = _suppressions({"app.py": "# mypy: ignore-errors\nx = 1\n", "index.ts": "/* eslint-disable */\n"})
        self.assertEqual(found[("app.py", "mypy")], (0, 0, True))

    def test_python_markers_in_their_other_documented_spellings(self) -> None:
        """#904: flake8 and ruff read noqa in any case and `# ruff: noqa` / `# flake8: noqa` as the whole file (ruff
        both, flake8 its own, not one naming codes); pylint `disable-next` and spaces around `=`; mutmut a
        `no mutate` after other pragmas."""
        for source, tool, found in (
            ("x = 1  # NOQA\n", "ruff check", (1, 0, False)),
            ("x = 1  # NoQA: E501\n", "flake8", (1, 0, False)),
            ("# ruff: noqa\nx = 1\n", "ruff check", (0, 0, True)),
            ("# flake8: noqa\nx = 1\n", "ruff check", (0, 0, True)),
            ("# flake8: NOQA\nx = 1\n", "flake8", (0, 0, True)),
            ("x = 1  # pylint: disable-next=invalid-name\n", "pylint", (1, 0, False)),
            ("x = 1  # pylint: disable = invalid-name, line-too-long\n", "pylint", (1, 0, False)),
            ("x = 1  # pragma: no cover, no mutate\n", "mutmut", (1, 0, False)),
        ):
            with self.subTest(source=source, tool=tool):
                self.assertEqual(_suppressions({"app.py": source}).get(("app.py", tool)), found)
        for source, tool in (("# ruff: noqa\nx = 1\n", "flake8"), ("# flake8: noqa: E501\nx = 1\n", "flake8")):
            with self.subTest(source=source, tool=tool):
                self.assertIsNone(_suppressions({"app.py": source}).get(("app.py", tool)))

    def test_pylint_s_rules_listed_with_spaces_are_each_named(self) -> None:
        facts = project_facts({"app.py": "x = 1  # pylint: disable=a, b\n"}).of(Suppressions)
        self.assertEqual([each.rules for fact in facts for each in fact.found], [("a", "b")])


class InStringsTests(unittest.TestCase):
    """A marker inside a string literal is no suppression: the tools read theirs in code and comments (#969)."""

    def test_python_strings_hold_none(self) -> None:
        source = "a = \"x  # noqa\"\nb = '''\ny  # type: ignore\n'''\n"
        self.assertEqual(_suppressions({"app.py": source}), {})

    def test_a_comment_after_a_string_is_one(self) -> None:
        found = _suppressions({"app.py": 'a = "# noqa"  # noqa: E501 - a URL\n'})
        self.assertEqual(found[("app.py", "ruff check")], (1, 1, False))

    def test_an_escaped_quote_does_not_end_a_string(self) -> None:
        self.assertEqual(_suppressions({"app.py": 'a = "\\"  # noqa"\n'}), {})

    def test_c_and_cpp_strings_hold_none_raw_ones_too(self) -> None:
        source = 'const char* a = "// NOLINT";\nauto b = R"x(\n// NOLINT\n)x";\n'
        self.assertEqual(_suppressions({"main.cpp": source}), {})

    def test_a_char_literal_opens_no_string(self) -> None:
        source = "char q = '\"'; // NOLINT(bugprone-x) the quote is data\n"
        self.assertEqual(_suppressions({"main.cpp": source})[("main.cpp", "clang-tidy")], (1, 1, False))

    def test_go_raw_strings_and_javascript_templates_hold_none(self) -> None:
        self.assertEqual(_suppressions({"main.go": "package main\nvar s = `//nolint`\n"}), {})
        self.assertEqual(_suppressions({"a.js": "const s = `\n// eslint-disable-next-line\n`;\n"}), {})

    def test_rust_raw_strings_and_lifetimes(self) -> None:
        source = "fn f<'a>(s: &'a str) {}\nconst S: &str = r#\"#[allow(clippy::all)]\"#;\n"
        self.assertEqual(_suppressions({"src/lib.rs": source}), {})

    def test_a_heredoc_is_a_literal_its_quotes_open_none(self) -> None:
        """Ruby's and PHP's heredocs hold text: a quote in it (`It's`) opens no string that hides a later marker."""
        ruby = "x = <<~EOS\n  It's fine\nEOS\nfoo # rubocop:disable Style/Foo\nbar 'baz'\n"
        self.assertEqual(_suppressions({"app.rb": ruby})[("app.rb", "RuboCop")], (1, 0, False))
        php = "<?php\n$x = <<<EOS\nIt's fine\nEOS;\nfoo(); // @phpstan-ignore-line\n$y = 'z';\n"
        self.assertEqual(_suppressions({"a.php": php})[("a.php", "PHPStan")], (1, 0, False))
        # A marker inside a heredoc, or a nowdoc, is none.
        self.assertEqual(_suppressions({"app.rb": "x = <<-'EOS'\n  # rubocop:disable Style/Foo\n  EOS\n"}), {})
        self.assertEqual(_suppressions({"a.php": "<?php\n$x = <<<'EOS'\n// @phpstan-ignore-line\nEOS;\n"}), {})

    def test_ruby_s_other_quotes_open_no_string(self) -> None:
        """A character literal (`?'`), a percent literal (`%q(It's)`) and an `=begin` comment hold a quote that opens no
        string; a quoted string ends with its line (#969)."""
        later = "foo # rubocop:disable Style/Foo\nbar 'baz'\n"
        for before in ("c = ?'\n", "c = %q(It's)\n", "c = %w[it's]\n", "=begin\nit's\n=end\n", "c = 'it\n"):
            with self.subTest(before=before):
                found = _suppressions({"app.rb": before + later})
                self.assertEqual(found.get(("app.rb", "RuboCop")), (1, 0, False), found)
        # Inside a percent literal a marker is none; a ternary's `?` is no character literal.
        self.assertEqual(_suppressions({"app.rb": "c = %q(# rubocop:disable Style/Foo)\n"}), {})
        ternary = "c = x ? 'a' : 'b' # rubocop:disable Style/Foo\n"
        self.assertEqual(_suppressions({"app.rb": ternary})[("app.rb", "RuboCop")], (1, 0, False))
        php = "<?php\n$c = 'it\nfoo(); // @phpstan-ignore-line\n"
        self.assertEqual(_suppressions({"a.php": php})[("a.php", "PHPStan")], (1, 0, False))

    def test_matches_are_looked_for_past_each_literal(self) -> None:
        """A match in a literal is looked past one character; one at or after its end counts; an empty match moves on
        a character (#969)."""
        from project_validator.facts.suppressions import _outside

        def starts(pattern: str, text: str, literals: tuple[tuple[int, int], ...]) -> list[int]:
            return [found.start() for found in _outside(re.compile(pattern), text, literals)]

        self.assertEqual(starts("a", "aa", ((0, 1),)), [1])
        self.assertEqual(starts("a", "xa", ((0, 1),)), [1])
        self.assertEqual(starts("a", "aa", ()), [0, 1])
        # A plugin's marker may match empty: each place once, the text's end included, and the scan ends.
        self.assertEqual(starts("x*", "ab", ()), [0, 1, 2])
        self.assertEqual(starts("x*", "ab", ((0, 1),)), [1, 2])

    def test_a_template_with_a_substitution_is_no_plain_string(self) -> None:
        from project_validator.facts.suppressions import string_values

        text = "a = `./${x}.js`; b = './plugin.js'\n"
        self.assertEqual(list(string_values(text, "JavaScript")), ["./plugin.js"])

    def test_a_string_never_closed_keeps_the_marker(self) -> None:
        """A file the table cannot split is read as before: a parse problem is no reason to lose a suppression."""
        self.assertEqual(_suppressions({"app.py": 'a = "x  # noqa\n'})[("app.py", "ruff check")], (1, 0, False))

    def test_a_formatter_switch_in_a_string_switches_nothing(self) -> None:
        """A formatter's markers are found in the text with its strings blanked: an off there leaves nothing off."""
        self.assertEqual(_suppressions({"main.cpp": 'const char* a = "// clang-format off";\n'}), {})
        found = _suppressions({"main.cpp": "// clang-format off\nint a;\n"})
        self.assertEqual(found[("main.cpp", "clang-format")], (1, 0, False))

    def test_a_suppression_s_own_strings_are_kept(self) -> None:
        """Java names its rules, and Rust its reason, in strings of the suppression itself."""
        java = '@SuppressWarnings("MissingOverride") // the interface is generated\nclass A {}\n'
        self.assertEqual(_suppressions({"A.java": java})[("A.java", "Error Prone")], (1, 1, False))
        rust = '#[allow(clippy::needless_return, reason = "kept for the macro")]\nfn f() {}\n'
        self.assertEqual(_suppressions({"src/lib.rs": rust})[("src/lib.rs", "clippy")], (1, 1, False))


class ReasonAboveTests(unittest.TestCase):
    """#711: the line above a suppression gives its reason only when it is a comment in the file's own language."""

    def _reasons(self, files: Mapping[str, str]) -> list[tuple[int, str]]:
        found = project_facts(files).of(Suppressions)
        return sorted({(each.line, each.reason) for fact in found for each in fact.found})

    def test_a_directive_above_a_pragma_is_no_comment(self) -> None:
        source = (
            "#pragma GCC diagnostic push\n"
            '#pragma GCC diagnostic ignored "-Wnull-dereference"\n'
            "// GCC cannot see the check below.\n"
            '#pragma GCC diagnostic ignored "-Wconversion"\n'
            "/* The value fits. */\n"
            '#pragma GCC diagnostic ignored "-Wsign-compare"\n'
            "#include <vector>\n"
            "#pragma warning(disable : 4244)\n"
        )
        self.assertEqual(
            self._reasons({"lib.cpp": source}),
            [(2, ""), (4, "GCC cannot see the check below."), (6, "The value fits."), (8, "")],
        )

    def test_an_attribute_above_an_attribute_is_no_comment(self) -> None:
        source = (
            "#[inline]\n#[allow(clippy::unwrap_used)]\nfn f() {}\n"
            "// Checked by the caller.\n#[allow(clippy::unwrap_used)]\nfn g() {}\n"
        )
        files = {"Cargo.toml": '[package]\nname = "a"\n', "src/lib.rs": source}
        self.assertEqual(self._reasons(files), [(2, ""), (5, "Checked by the caller.")])

    def test_a_comment_above_a_run_of_directives_gives_each_pragma_s_reason(self) -> None:
        """The run a pragma stands in may hold other pragmas and the conditionals around them, indented or not."""
        source = (
            "// MSVC has a broken warning for unreachable code in this block\n"
            "#ifdef _MSC_VER\n"
            "  #pragma warning(push)\n"
            "  #pragma warning(disable : 4702)\n"
            "#pragma warning(disable : 4127)\n"
            "#endif\n"
        )
        reason = "MSVC has a broken warning for unreachable code in this block"
        self.assertEqual(self._reasons({"lib.cpp": source}), [(4, reason), (5, reason)])

    def test_each_directive_of_a_run_may_stand_between(self) -> None:
        for between in (
            "#pragma GCC diagnostic push",
            "# pragma once",
            "#if defined(__GNUC__)",
            "#ifdef __GNUC__",
            "#ifndef _MSC_VER",
            "#elif defined(__clang__)",
            "#elifdef __clang__",
            "#elifndef _MSC_VER",
            "#else",
        ):
            with self.subTest(between=between):
                source = f'// The value fits.\n{between}\n#pragma GCC diagnostic ignored "-Wconversion"\n'
                self.assertEqual(self._reasons({"lib.c": source}), [(3, "The value fits.")])

    def test_any_other_line_ends_the_run(self) -> None:
        others = (
            "",
            "#include <vector>",
            "#define FITS 1",
            "#undef FITS",
            "#endif",
            "int fits; // no #ifdef",
            "#pragmatic",
        )
        for between in others:
            with self.subTest(between=between):
                source = (
                    f"// The value fits.\n{between}\n#pragma GCC diagnostic push\n"
                    '#pragma GCC diagnostic ignored "-Wconversion"\n'
                )
                self.assertEqual(self._reasons({"lib.cpp": source}), [(4, "")])

    def test_a_run_from_the_top_of_the_file_has_no_comment_above(self) -> None:
        source = "#pragma warning(push)\n#pragma warning(disable : 4702)\nint x;\n// The last line.\n"
        self.assertEqual(self._reasons({"lib.cpp": source}), [(2, "")])

    def test_only_a_suppression_that_is_of_the_run_looks_above_it(self) -> None:
        """A marker in a comment on a line of code takes its reason from that line or the one above, as before."""
        source = "// Windows only.\n#ifdef _WIN32\nint x = (int)y; // NOLINT(google-readability-casting)\n#endif\n"
        self.assertEqual(self._reasons({"lib.cpp": source}), [(3, "")])

    def test_a_comment_above_a_run_of_attributes_gives_the_reason(self) -> None:
        source = (
            "// The bindings are generated.\n#![no_std]\n#![allow(non_snake_case)]\n"
            "// Checked by the caller.\n#[inline]\n#[allow(clippy::unwrap_used)]\nfn f() {}\n"
            "mod m {\n    // The table is generated.\n    #[rustfmt::skip]\n    #[allow(dead_code)]\n    fn g() {}\n}\n"
        )
        files = {"Cargo.toml": '[package]\nname = "a"\n', "src/lib.rs": source}
        self.assertEqual(
            self._reasons(files),
            [(3, "The bindings are generated."), (6, "Checked by the caller."), (11, "The table is generated.")],
        )

    def test_a_comment_above_a_run_of_annotations_gives_the_reason(self) -> None:
        source = (
            "class A {\n    // The old API returns a raw type.\n    @Override\n"
            '    @SuppressWarnings("unchecked")\n    public void f() {}\n'
            '    int n;\n    @Override\n    @SuppressWarnings("rawtypes")\n    public void g() {}\n}\n'
        )
        self.assertEqual(self._reasons({"A.java": source}), [(4, "The old API returns a raw type."), (8, "")])

    def test_a_language_s_run_is_its_own(self) -> None:
        """Python lists no run: a marker in a comment beside a decorator is no annotation, as Java's would be."""
        source = "# The plugin registers itself.\n@register\n@legacy  # noqa: F821\ndef f(): ...\n"
        self.assertEqual(self._reasons({"app.py": source}), [(3, "")])

    def test_a_hash_starts_a_comment_in_php_but_not_an_attribute(self) -> None:
        source = (
            "<?php\n#[Pure]\n// @phpstan-ignore-next-line\nf();\n"
            "# The stub lacks this.\n// @phpstan-ignore-next-line\ng();\n"
        )
        self.assertEqual(self._reasons({"app.php": source}), [(3, ""), (6, "The stub lacks this.")])

    def test_each_language_s_own_comments_give_the_reason(self) -> None:
        for path, source, reason in (
            (
                "Lib.fs",
                "(* The mutant is equivalent. *)\n// Stryker disable all\nlet x = 1\n",
                "The mutant is equivalent.",
            ),
            (
                "Lib.fs",
                "// The mutant is equivalent.\n// Stryker disable all\nlet x = 1\n",
                "The mutant is equivalent.",
            ),
            (
                "app.rb",
                "# The DSL needs this name.\nx = 1 # rubocop:disable Naming/MethodName\n",
                "The DSL needs this name.",
            ),
            (
                "app.py",
                "# The import registers the plugin.\nimport plugin  # noqa: F401\n",
                "The import registers the plugin.",
            ),
            (
                "main.go",
                "/* The error is logged by the caller. */\nf() //nolint:errcheck\n",
                "The error is logged by the caller.",
            ),
        ):
            with self.subTest(path=path, source=source):
                self.assertEqual(self._reasons({path: source}), [(2, reason)])

    def test_every_language_with_a_suppression_syntax_lists_its_comments(self) -> None:
        listed = [language for entry in policy_tables.load("comments")["comments"] for language in entry["languages"]]
        self.assertEqual(
            sorted(listed), sorted({language for marker in known_markers() for language in marker.languages})
        )

    def test_a_language_that_lists_none_gets_no_reason_from_the_line_above(self) -> None:
        """A plugin's marker for a language the table does not know: the suppression's own text may still say why."""
        ignore = re.compile(r"luacheck:\s*ignore(?P<codes>)(?P<reason>[^\n]*)")
        marker = Marker(tool="luacheck", languages=frozenset({"Lua"}), pattern=ignore)
        source = "-- The global is the API.\nx = 1 -- luacheck: ignore\ny = 2 -- luacheck: ignore, set by the host\n"
        found = [each for fact in _marked(source, marker) for each in fact.found]
        self.assertEqual([(each.line, each.reason) for each in found], [(2, ""), (3, ", set by the host")])


class UnsafeRustTests(unittest.TestCase):
    """#661: each `unsafe` is a rustc suppression; its reason is a `// SAFETY:` comment."""

    def _found(self, code: str) -> list[tuple[int, tuple[str, ...], str]]:
        facts = project_facts({"Cargo.toml": "[package]\nname = 'a'\n", "src/lib.rs": code}).of(Suppressions)
        return [(each.line, each.rules, each.reason) for fact in facts if fact.tool == "rustc" for each in fact.found]

    def test_comments_strings_raw_identifiers_and_fn_pointer_types_are_no_uses(self) -> None:
        code = (
            "// unsafe { x }\n/* outer /* unsafe { */ still a comment */\n"
            'const S: &str = "unsafe { \\" }";\nconst R: &str = r#"unsafe { "x" }"#;\n'
            "const Q: char = '\"';\nfn r#unsafe<'a>(x: &'a u8) {}\n"
            'type F = unsafe fn(u8);\ntype G = unsafe extern "C" fn();\nunsafe { f() }\n'
        )
        self.assertEqual(self._found(code), [(9, ("unsafe block",), "")])

    def test_each_kind_of_use_is_named(self) -> None:
        code = 'unsafe fn f() {}\nunsafe impl Send for T {}\nunsafe trait U {}\nunsafe extern "C" {}\nunsafe{}\n'
        self.assertEqual(
            [rules for _, rules, _ in self._found(code)],
            [("unsafe fn",), ("unsafe impl",), ("unsafe trait",), ("unsafe extern block",), ("unsafe block",)],
        )

    def test_the_reason_is_the_safety_comment_above_on_or_inside_it(self) -> None:
        code = (
            "// SAFETY: the pointer is\n// never null\n#[inline]\nunsafe impl Send for T {}\n"
            "let a = unsafe { *p }; // Safety: checked above\n"
            "let b = unsafe {\n    /* SAFETY: aligned */\n    *p\n};\n"
            "// SAFETY:\nunsafe impl Sync for T {}\n"
            "// a comment, but no SAFETY marker\nunsafe impl Sync for U {}\n"
        )
        self.assertEqual(
            [(line, reason) for line, _, reason in self._found(code)],
            [(4, "the pointer is never null"), (5, "checked above"), (6, "aligned"), (11, ""), (13, "")],
        )

    def test_a_safety_comment_above_the_statement_holding_it_counts_as_clippy_s_does(self) -> None:
        """clippy's undocumented_unsafe_blocks walks up through enclosing expressions to the statement."""
        code = (
            "fn f() {\n    // SAFETY: p is valid\n    let x =\n        unsafe { *p };\n"
            "    // SAFETY: the chain keeps p alive\n    let y = foo\n        .bar(1, 2)\n"
            "        .baz(unsafe { *p });\n"
            "    // SAFETY: only for z\n    let z = 1;\n    let w =\n        unsafe { *p };\n}\n"
        )
        self.assertEqual(
            [(line, reason) for line, _, reason in self._found(code)],
            [(4, "p is valid"), (8, "the chain keeps p alive"), (12, "")],
        )

    def test_a_safety_comment_above_a_match_arm_is_that_arm_s_only(self) -> None:
        code = "let v = match k {\n    // SAFETY: a is valid\n    A => unsafe { f() },\n    B => unsafe { g() },\n};\n"
        self.assertEqual([(line, reason) for line, _, reason in self._found(code)], [(3, "a is valid"), (4, "")])

    def test_a_source_cut_short_still_yields_its_uses(self) -> None:
        """An escaped char literal is skipped whole; an unclosed block or comment runs to the end."""
        code = "const C: char = '\\'';\nfn f() {\n    unsafe { g('{') /* SAFETY: g is pure"
        self.assertEqual(self._found(code), [(3, ("unsafe block",), "g is pure")])

    def test_a_doc_comment_s_safety_section_is_the_reason_for_a_fn_or_trait(self) -> None:
        code = "/// Reads it.\n///\n/// # Safety\n///\n/// `p` must be valid.\npub unsafe fn f(p: *const u8) {}\n"
        self.assertEqual(self._found(code), [(6, ("unsafe fn",), "`p` must be valid.")])


if __name__ == "__main__":
    unittest.main()
