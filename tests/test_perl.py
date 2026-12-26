"""The Perl profile's rules, judged by the generic checks in the MakeMaker distribution and plain modules layouts."""

from __future__ import annotations

import unittest

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.coverage import coverage
from project_validator.checks.dependency_audit import dependency_audit
from project_validator.checks.license import license_
from project_validator.checks.platform_matrix import platform_matrix
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Check, Result, Status
from project_validator.ecosystems.perl import ACTIONS, PERL_ECOSYSTEM, PERL_MODULES, PROVE, STRICT_AND_WARNINGS
from project_validator.facts import Facts, Origin, Setting
from tests.support import (
    FIXTURES,
    GITHUB_WORKFLOW,
    ci,
    github_job,
    make_context,
    run_as,
    run_check,
    run_in_layout,
    temp_project,
    uses,
)
from tests.support import command as shell_command

PERL = frozenset({"Perl"})
MIT_TEXT = (FIXTURES / "well_configured_cpp" / "LICENSE").read_text(encoding="utf-8")
TEST = {"t/shop.t": "use Test::More;\nok(1, 'works');\ndone_testing;\n"}
STRICT = "package Shop;\nuse strict;\nuse warnings;\n1;\n"
PERL_MATRIX = """\
    jobs:
      test:
        runs-on: ${{ matrix.os }}
        strategy:
          matrix:
            os: [ubuntu-latest, windows-latest]
            perl: ["5.38", "5.40"]
        steps:
          - uses: shogo82148/actions-setup-perl@v1
            with:
              perl-version: ${{ matrix.perl }}
          - run: prove -l t
    """


def _pragmas(text: str) -> dict[str, object]:
    return {
        setting.key: setting.value for setting in PERL_MODULES.read("lib/Shop.pm", text) if isinstance(setting, Setting)
    }


class RecognitionTests(unittest.TestCase):
    def test_modules_and_the_distributions_build_files(self) -> None:
        with temp_project({"lib/Shop.pm": STRICT, "bin/shop.pl": "", "t/shop.t": "", "lib/Shop.pod": ""}) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, structure.build_systems), (PERL, frozenset()))
        self.assertEqual(structure.unrecognised_suffixes, ())
        # A .pl file alone may be Prolog.
        with temp_project({"family.pl": "parent(tom, bob).\n"}) as root:
            self.assertEqual(make_context(root).structure.languages, frozenset())
        files = {"Build.PL": "", "dist.ini": "", "cpanfile": "", "lib/Shop.pm": STRICT}
        with temp_project(files) as root:
            structure = make_context(root).structure
        self.assertEqual(structure.build_systems, frozenset({"Module::Build", "Dist::Zilla", "cpanfile"}))

    def test_the_pragmas_a_module_starts_with(self) -> None:
        self.assertEqual(_pragmas(STRICT), {"strict": True, "warnings": True})
        self.assertEqual(_pragmas("package Shop;\nuse strict;\n1;\n"), {"strict": True, "warnings": False})
        moose = {"strict": True, "warnings": True, "uses": ("Moose",)}
        self.assertEqual(_pragmas("package Shop;\nuse Moose;\n1;\n"), moose)
        self.assertEqual(_pragmas("use v5.36;\npackage Shop;\n1;\n"), {"strict": True, "warnings": True})
        self.assertEqual(_pragmas("use v5.12;\npackage Shop;\n1;\n"), {"strict": True, "warnings": False})
        self.assertEqual(_pragmas("package Shop;\n1;\n"), {"strict": False, "warnings": False})

    def test_ci_usage(self) -> None:
        used = ("prove -l t", "cpanm --installdeps .", "uses: shogo82148/actions-setup-perl@v1", "cover -test")
        for text in (*used, "prove -l t && cover -report codecov", "make test\ncover -report"):
            with self.subTest(text=text):
                self.assertTrue(uses(PERL_ECOSYSTEM, text))
        for text in ("npm test", "raco cover -f codecov .", "go tool cover -html=c.out"):
            with self.subTest(text=text):
                self.assertFalse(uses(PERL_ECOSYSTEM, text))


class PerlTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, PERL_ECOSYSTEM)

    def test_the_test_runners_run_the_t_files(self) -> None:
        for line in ("prove -lv t", "make test", "./Build test", "dzil test", "cover -test", "yath test"):
            with self.subTest(line=line):
                self.assertEqual(self._run(tests_run, {**TEST, **ci(line)}).status, Status.PASS)
        test2 = {"t/shop.t": "use Test2::V0;\nis(1, 1);\ndone_testing;\n", **ci("prove -l t")}
        self.assertEqual(self._run(tests_run, test2).status, Status.PASS)
        self.assertEqual(self._run(tests_run, {**TEST, **ci("perl Makefile.PL")}).status, Status.FAIL)
        self.assertEqual(self._run(tests_run, ci("prove -l t")).status, Status.FAIL)

    def test_tests_that_print_tap_themselves_are_tests(self) -> None:
        """`t/*.t` scripts that print their own TAP (`print "ok 1\\n"`), with no test module, are tests (#482)."""
        plain = {"t/XMP.t": 'BEGIN { $| = 1; print "1..2\\n"; }\nprint "ok 1\\n";\nprint "not ok 2\\n";\n'}
        self.assertEqual(self._run(tests_run, {**plain, **ci("make test")}).status, Status.PASS)
        script = {"t/helper.t": 'print "loading\\n";\n', **ci("make test")}
        self.assertEqual(self._run(tests_run, script).status, Status.FAIL)

    def test_dist_ini_declares_the_license_dzil_writes(self) -> None:
        """dist.ini's `license = Perl_5` stands in for the LICENSE Dist::Zilla writes at build time (#238); beside a
        license file, it is compared with the file."""
        dist = {"dist.ini": "name = Shop\nlicense = Perl_5\ncopyright_holder = A\n", "lib/Shop.pm": STRICT}
        result = run_check(license_, dist)
        self.assertEqual(result.message, "no license file; the manifest declares Artistic-1.0-Perl, GPL-1.0-or-later")
        mit = {**dist, "dist.ini": "name = Shop\nlicense = MIT\n", "LICENSE": MIT_TEXT}
        self.assertEqual(run_check(license_, mit).status, Status.PASS)
        apache = {**mit, "dist.ini": "name = Shop\nlicense = Apache_2_0\n"}
        self.assertIn("dist.ini declares Apache-2.0", run_check(license_, apache).details[0])

    def test_devel_cover_counts_branches_and_conditions(self) -> None:
        for files in (
            ci("cover -test"),
            ci("prove -l t", "cover -report codecov"),
            github_job("ubuntu-latest", "HARNESS_PERL_SWITCHES=-MDevel::Cover prove -l t"),
        ):
            with self.subTest(files=files):
                result = self._run(coverage, files)
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn("branch coverage is reported with Devel::Cover", result.message)
        self.assertEqual(self._run(coverage, ci("prove -l t")).status, Status.FAIL)

    def test_perltidy_and_tidyall(self) -> None:
        for line in ("perltidy --assert-tidy lib/Shop.pm", "perltidy -ast -q lib/Shop.pm", "tidyall --check-only -a"):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)), Result.passed("CI enforces the perltidy style"))
        styled = {".perltidyrc": "--profile=pbp\n", **ci("perltidy --assert-tidy lib/Shop.pm")}
        self.assertEqual(self._run(code_formatting, styled).message, ".perltidyrc is defined and CI runs perltidy")
        for line in ("perltidy -b lib/Shop.pm", "tidyall -a"):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)).status, Status.FAIL)

    def test_the_modules_that_use_strict_and_warnings_are_counted(self) -> None:
        for names, said in ((("Shop",), "1 module"), (("Shop", "Cart"), "2 modules, every one")):
            with self.subTest(said=said), temp_project({f"lib/{name}.pm": STRICT for name in names}) as root:
                found = STRICT_AND_WARNINGS.found(make_context(root).facts, None)
                self.assertEqual([evidence.where for evidence in found], [said])

    def test_every_module_must_use_strict_and_warnings_and_perlcritic_must_run(self) -> None:
        passed = Result.passed(
            "strict Perl pragmas and lints are enabled: use strict and use warnings in every module, perlcritic"
        )
        self.assertEqual(self._run(compiler_warnings, ci("perlcritic lib t")), passed)
        critic_test = {"t/perlcritic.t": "use Test::Perl::Critic;\nall_critic_ok();\n"}
        self.assertEqual(self._run(compiler_warnings, critic_test), passed)
        lax = {"lib/Shop/Cart.pm": "package Shop::Cart;\nuse strict;\n1;\n", **ci("perlcritic lib")}
        result = self._run(compiler_warnings, lax)
        # The modules that lack them are named (upstream #248), each with the pragma it lacks (exiftool's, #489).
        self.assertEqual(
            result,
            Result.failed(
                "the core of the Perl pragmas and lints is missing: use strict and use warnings in every module",
                "found perlcritic",
                "enable use strict and use warnings in every module",
                "use strict and use warnings in every module: missing in lib/Shop/Cart.pm (use warnings)",
                cause="no-core",
            ),
        )
        neither = {"lib/Shop/Cart.pm": "package Shop::Cart;\n1;\n", **ci("perlcritic lib")}
        self.assertIn(
            "use strict and use warnings in every module: missing in lib/Shop/Cart.pm (use strict, use warnings)",
            self._run(compiler_warnings, neither).details,
        )
        # Installing Perl::Critic is not running it.
        self.assertEqual(self._run(compiler_warnings, ci("cpanm Test::Perl::Critic")).status, Status.WARN)

    def test_warnings_are_fatal_in_the_modules_or_the_tests(self) -> None:
        fatal = {"lib/Shop.pm": "package Shop;\nuse strict;\nuse warnings FATAL => 'all';\n1;\n"}
        self.assertEqual(
            self._run(warnings_as_errors, fatal),
            Result.passed("warnings are treated as errors with use warnings FATAL => 'all'"),
        )
        tested = {"t/shop.t": "use Test::More;\nuse Test::Warnings;\nok(1);\ndone_testing;\n"}
        self.assertEqual(
            self._run(warnings_as_errors, tested),
            Result.passed("warnings are treated as errors with Test::Warnings in the tests"),
        )
        self.assertEqual(self._run(warnings_as_errors, TEST).status, Status.FAIL)

    def test_perlcritic_is_the_static_analyzer_and_cpan_audit_the_auditor(self) -> None:
        configured = {".perlcriticrc": "severity = 3\n", **ci("perlcritic lib t")}
        self.assertEqual(self._run(static_analysis, configured), Result.passed("perlcritic (.perlcriticrc) runs"))
        self.assertEqual(self._run(static_analysis, ci("tidyall -a")), Result.passed("perlcritic runs"))
        self.assertEqual(self._run(static_analysis, ci("prove -l t")).status, Status.FAIL)
        self.assertEqual(
            self._run(dependency_audit, ci("cpan-audit deps .")),
            Result.passed("CI audits the dependencies with cpan-audit"),
        )

    def test_the_outputs_of_each_build_system_must_be_ignored(self) -> None:
        distribution = "MakeMaker distribution"
        full = {".gitignore": "blib/\nMYMETA.*\ncover_db/\n"}
        self.assertEqual(run_in_layout(self, distribution, vcs_ignore, full).status, Status.PASS)
        result = run_in_layout(self, distribution, vcs_ignore, {".gitignore": "blib/\ncover_db/\n"})
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("MYMETA.*", " ".join((result.message, *result.details)))
        module_build = {
            "Build.PL": "",
            ".gitignore": "blib/\nMYMETA.*\ncover_db/\n_build/\n",
            "cpanfile": "",
            "local/": "",
        }
        module_build = {key: value for key, value in module_build.items() if not key.endswith("/")}
        result = run_in_layout(self, distribution, vcs_ignore, module_build)
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("local/", " ".join((result.message, *result.details)))
        # Plain modules write no distribution outputs: only Devel::Cover's database.
        self.assertEqual(
            run_in_layout(self, "Perl modules", vcs_ignore, {".gitignore": "cover_db/\n"}).status, Status.PASS
        )
        self.assertEqual(run_in_layout(self, "Perl modules", vcs_ignore, {".gitignore": "blib/\n"}).status, Status.WARN)

    def test_a_dist_zilla_distribution_writes_blib_in_its_build_directory(self) -> None:
        """dzil builds in .build/ (or Name-1.0/), so a Dist::Zilla-only distribution writes no blib/ or MYMETA files
        at its root; one with a Makefile.PL too does."""
        dzil = {"dist.ini": "name = Shop\n", "lib/Shop.pm": STRICT, ".gitignore": "/.build\n/Shop-*\ncover_db/\n"}
        with temp_project(dzil) as root:
            self.assertEqual(vcs_ignore.run(make_context(root)).status, Status.PASS)
        with temp_project({**dzil, "Makefile.PL": ""}) as root:
            self.assertIn("blib", vcs_ignore.run(make_context(root)).message)

    def test_the_platform_matrix_counts_perl_versions(self) -> None:
        result = self._run(platform_matrix, {GITHUB_WORKFLOW: PERL_MATRIX})
        self.assertIn("2 Perl versions (5.38, 5.40)", result.message)
        for line, version in (
            ("docker run perl:5.36 prove -l t", "5.36"),
            ("perlbrew install perl-5.38.2 && prove -l t", "5.38.2"),
            ("prove -l t", "default"),
        ):
            with self.subTest(line=line):
                self.assertIn(f"1 Perl version ({version})", self._run(platform_matrix, ci(line)).message)


class ModuleBuildActionTests(unittest.TestCase):
    """A Module::Build subclass's action that depends on `test` runs the tests when ./Build runs it, and only then."""

    ACTION = Setting(origin=Origin(path="inc/MyBuilder.pm"), tool=ACTIONS, key="authortest", value=True, heuristic=True)

    def test_build_running_an_action_that_depends_on_test_runs_the_tests(self) -> None:
        for line in ("./Build authortest", "Build authortest", "perl Build authortest"):
            with self.subTest(line=line):
                self.assertIsNotNone(PROVE.claims(shell_command(line), Facts([self.ACTION])))

    def test_other_actions_and_lookalikes_do_not(self) -> None:
        for line in (
            "./Build dist",
            "./Build",
            "perl Build",
            "perl Build dist",
            "perl Build.PL authortest",
            "make authortest",
            "perl Makefile.PL authortest",
            "authortest",
        ):
            with self.subTest(line=line):
                self.assertIsNone(PROVE.claims(shell_command(line), Facts([self.ACTION])))

    def test_without_the_action_build_runs_no_tests(self) -> None:
        self.assertIsNone(PROVE.claims(shell_command("./Build authortest"), Facts()))
