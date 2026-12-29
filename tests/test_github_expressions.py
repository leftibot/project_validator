"""GitHub Actions expressions, evaluated as far as a checkout shows their values."""

from __future__ import annotations

import unittest

from emptyproof.ci.github_expressions import Known, evaluate, rendered, requirement

KNOWN = Known(
    os="linux",
    matrix={"compiler": "gcc-14", "config": {"os": "windows-latest"}, "shared": True, "generator": None},
    env={"CLANG_TIDY_VERSION": "19.1.1"},
)


class EvaluateTests(unittest.TestCase):
    def test_what_the_checkout_shows(self) -> None:
        for condition, expected in (
            ("runner.os != 'Windows'", True),
            ("${{ runner.os == 'windows' }}", False),  # comparisons ignore case
            ("matrix.generator != ''", False),  # null is empty
            ("matrix.config.os == 'windows-latest'", True),
            ("matrix.shared", True),
            ("matrix.compiler.version == ''", True),  # a property of a string is null
            ("!matrix.shared", False),
            ("contains(matrix.compiler, 'llvm') && !contains(matrix.compiler, env.CLANG_TIDY_VERSION)", False),
            ("startsWith(matrix.compiler, 'GCC') || endsWith(matrix.compiler, '13')", True),
            ("(runner.os == 'Linux') && 1 == 1.0", True),
            ("'it''s' == 'IT''S'", True),
            ("true && null", False),
            ("success()", True),
            ("always()", True),
            ("failure()", False),
            ("cancelled()", False),
        ):
            with self.subTest(condition=condition):
                self.assertEqual(evaluate(condition, KNOWN), expected)

    def test_what_it_does_not_show_decides_nothing_unless_the_rest_does(self) -> None:
        for condition, expected in (
            ("github.event_name == 'push'", None),
            ("!github.event.pull_request", None),
            ("github.event_name == 'push' && runner.os == 'Windows'", False),
            ("github.event_name == 'push' || runner.os == 'Linux'", True),
            ("github.event_name == 'push' || runner.os == 'Windows'", None),
            ("steps.build.outcome == 'success' && runner.os == 'Linux'", None),
            ("contains(fromJSON('[1]'), 1)", None),
            ("contains(github.ref, 'tags')", None),
            ("hashFiles('**/x')", None),
            ("runner.os == ", None),
            ("runner.os == 'Linux' 'extra'", None),
            ("runner.os == $", None),
            ("", None),
        ):
            with self.subTest(condition=condition):
                self.assertEqual(evaluate(condition, KNOWN), expected)

    def test_a_step_supposed_to_have_failed_alone_settles_the_outcomes(self) -> None:
        """Upstream #783: what a condition does when one step failed and the others did not."""
        supposed = Known(os="linux", matrix={}, env={}, failed="lint")
        for condition, expected in (
            ("steps.lint.outcome == 'failure'", True),
            ("steps.lint.outcome != 'success'", True),
            ("steps.build.outcome == 'failure'", False),
            ("steps.build.outcome == 'success'", True),
            ("steps.lint-fix.outcome == 'failure'", False),
            ("steps.lint.conclusion == 'failure'", None),  # only the outcome is supposed
            ("needs.lint.outcome == 'failure'", None),  # and only a step's
            ("steps.lint.outputs.outcome == 'failure'", None),  # an output named so
            ("steps.lint.outcome == 'failure' && steps.lint.outputs.count != '0'", None),
            ("failure() && steps.lint.outcome == 'failure'", False),
        ):
            with self.subTest(condition=condition):
                self.assertEqual(evaluate(condition, supposed), expected)
        self.assertIsNone(evaluate("steps.lint.outcome == 'failure'", KNOWN))

    def test_an_unknown_runner_os_is_unknown(self) -> None:
        self.assertIsNone(evaluate("runner.os == 'Linux'", Known(os="unknown", matrix={}, env={})))

    def test_a_matrix_computed_by_an_expression_is_unknown(self) -> None:
        """A condition on an unexpanded matrix (`${{ fromJSON(...) }}`) is unknown, not false: the step is kept."""
        known = Known(os="linux", matrix={}, env={}, matrix_known=False)
        self.assertIsNone(evaluate("matrix.coverage == 'true'", known))
        self.assertIsNone(evaluate("matrix.lint", known))
        self.assertTrue(evaluate("runner.os == 'Linux'", known))


class RequirementTests(unittest.TestCase):
    """What an undecided condition requires (upstream #361): nothing when it rests on the run (event, branch, changes,
    an earlier step), which some runs satisfy; itself when it rests on configuration the checkout does not show (a
    secret, a repository variable, hashFiles())."""

    def test_a_condition_on_the_run_holds_in_some_runs(self) -> None:
        computed = Known(os="linux", matrix={}, env={}, matrix_known=False)
        for condition, known in (
            ("github.event_name == 'push'", KNOWN),
            ("!github.event.pull_request", KNOWN),
            ("contains(github.ref, 'tags') || github.ref_name == 'main'", KNOWN),
            ("steps.changes.outputs.cpp == 'true' && runner.os == 'Linux'", KNOWN),
            ("needs.plan.outputs.coverage", KNOWN),
            ("github.run_attempt > 1", KNOWN),
            ("matrix.coverage == 'true'", computed),
            ("github.repository == 'argoproj/argo-cd' || vars.enable_codeql", KNOWN),  # argo-cd's CodeQL
            ("startsWith(github.event.commits[0].message, 'fix:')", KNOWN),  # asyncapi's release
            ("github.event.pull_request.labels[0] == 'x'", KNOWN),
            ("inputs.rollback_run_id == ''", KNOWN),  # Humanizer's: a dispatch's input, empty in a push's run
        ):
            with self.subTest(condition=condition):
                self.assertIsNone(requirement(condition, known))

    def test_a_condition_on_configuration_is_required(self) -> None:
        for condition in (
            "secrets.CODECOV_TOKEN != ''",
            "vars.RUN_COVERAGE == 'true'",
            "github.event_name == 'push' && secrets.TOKEN != ''",
            "vars.A || secrets.B",
            "hashFiles('**/go.sum') != ''",
            "1 < 2",
            "runner.os == ",
        ):
            with self.subTest(condition=condition):
                self.assertEqual(requirement(condition, KNOWN), condition)

    def test_a_variable_set_to_an_expression_rests_on_what_it_tests(self) -> None:
        """`isRelease: ${{ startsWith(github.ref, 'refs/tags/') }}`, tested as `fromJson(env.isRelease)`."""
        env = {"isRelease": "${{ startsWith(github.ref, 'refs/tags/') }}", "token": "${{ secrets.T }}"}
        known = Known(os="linux", matrix={}, env=env)
        self.assertIsNone(requirement("fromJson(env.isRelease)", known))
        self.assertEqual(requirement("env.token != ''", known), "env.token != ''")

    def test_what_a_value_names_where_it_was_written_is_not_known_here(self) -> None:
        for known, condition in (
            (Known(os="linux", matrix={}, env={"A": "${{ env.A }}"}), "env.A"),  # names itself
            (Known(os="linux", matrix={}, env={}, inputs={"x": "${{ == }}"}), "inputs.x"),  # does not parse
        ):
            with self.subTest(condition=condition):
                self.assertEqual(requirement(condition, known), condition)

    def test_a_decided_condition_requires_nothing(self) -> None:
        self.assertIsNone(requirement("runner.os == 'Linux'", KNOWN))
        self.assertIsNone(requirement("secrets.X != '' && runner.os == 'Windows'", KNOWN))

    def test_an_environment_variable_the_job_does_not_set_is_empty(self) -> None:
        self.assertIs(evaluate("env.COVERAGE == 'true'", KNOWN), False)
        self.assertIs(evaluate("env.COVERAGE == ''", KNOWN), True)
        self.assertEqual(rendered("env.COVERAGE", KNOWN), "")


class UnreadOperatorTests(unittest.TestCase):
    """Ordering comparisons and indexes parse, but are not evaluated: unknown, unless the rest decides."""

    def test_unread_operators_are_unknown_unless_the_rest_decides(self) -> None:
        for condition, expected in (
            ("matrix.version < 3", None),
            ("github.event['pull_request']", None),
            ("runner.os == 'Windows' && matrix.version >= 3", False),
            ("github.event['inputs'].flag || runner.os == 'Linux'", True),
        ):
            with self.subTest(condition=condition):
                self.assertEqual(evaluate(condition, KNOWN), expected)


class DepthTests(unittest.TestCase):
    def test_deep_nesting_is_unknown(self) -> None:
        self.assertIsNone(evaluate("(" * 5000 + "true" + ")" * 5000, KNOWN))
        self.assertIsNone(rendered("${{ " + "(" * 5000 + "'a'" + ")" * 5000 + " }}", KNOWN))


class RenderedTests(unittest.TestCase):
    def test_values_are_rendered_as_github_renders_them(self) -> None:
        for expression, expected in (
            ("${{ runner.os }}", "Linux"),
            ("${{ matrix.compiler == 'gcc-14' }}", "true"),
            ("${{ matrix.generator }}", ""),
            ("${{ 3 }}", "3"),
            ("${{ 1.5 }}", "1.5"),
            # A number is written out in full, as JavaScript writes it, not in exponent notation.
            ("${{ 1234567 }}", "1234567"),
            ("${{ 123456789012 }}", "123456789012"),
            ("${{ 1234567 == '1234567' }}", "true"),
            ("${{ github.sha }}", None),
        ):
            with self.subTest(expression=expression):
                self.assertEqual(rendered(expression, KNOWN), expected)


class UndecidedOperandTests(unittest.TestCase):
    """With an unknown left operand of `||` or `&&`, the right may decide a condition but never the value:
    `${{ inputs.flags || '-DX=1' }}` may render either (#214)."""

    def test_an_unknown_left_operand_decides_a_condition_but_not_a_value(self) -> None:
        for expression, condition in (
            ("github.event.inputs.flags || '-DX=1'", True),
            ("github.event.inputs.flags && ''", False),
        ):
            with self.subTest(expression=expression):
                self.assertEqual(evaluate(expression, KNOWN), condition)
                self.assertIsNone(rendered(f"${{{{ {expression} }}}}", KNOWN))

    def test_an_undecided_value_compares_and_calls_as_unknown(self) -> None:
        for expression in (
            "(github.event.inputs.flags || 'x') == 'x'",
            "contains(github.event.inputs.flags || 'x', 'x')",
        ):
            with self.subTest(expression=expression):
                self.assertIsNone(evaluate(expression, KNOWN))

    def test_a_known_operand_still_renders_its_value(self) -> None:
        self.assertEqual(rendered("${{ matrix.generator || 'Ninja' }}", KNOWN), "Ninja")
        self.assertEqual(rendered("${{ (github.event.inputs.flags || 'x') && 'y' }}", KNOWN), "y")


class InputsAndJsonTests(unittest.TestCase):
    """A called workflow's `inputs.*` are what its caller passes; `fromJSON` reads a JSON value (#211)."""

    def test_inputs_are_known_where_the_caller_passes_them(self) -> None:
        known = Known(os="linux", matrix={}, env={}, inputs={"runner": "macos-latest", "flag": "true"})
        self.assertEqual(rendered("${{ inputs.runner }}", known), "macos-latest")
        self.assertIsNone(rendered("${{ inputs.other }}", known))
        self.assertTrue(evaluate("fromJSON(inputs.flag)", known))

    def test_from_json_reads_scalars_and_keeps_a_list_as_its_text(self) -> None:
        known = Known(os="linux", matrix={"labels": '["self-hosted", "linux"]'}, env={})
        self.assertEqual(rendered("${{ fromJSON(matrix.labels) }}", known), '["self-hosted", "linux"]')
        self.assertFalse(evaluate("fromJSON('false')", known))
        self.assertEqual(rendered("${{ fromJSON('3') }}", known), "3")
        self.assertIsNone(rendered("${{ fromJSON('{') }}", known))
