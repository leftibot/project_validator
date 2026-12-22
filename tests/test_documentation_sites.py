"""The documentation-site profile: six generators, the build as tests, the strict build, prose linters, outputs."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from project_validator.checks.committed_artifacts import committed_artifacts
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.type_checking import type_checking
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.ci.read_the_docs import _generator
from project_validator.core import Check, Result, Status
from project_validator.ecosystems.documentation import DOCUMENTATION, GENERATORS
from tests.layouts.documentation import BOOK, MKDOCS, PAGES
from tests.support import ci, github_action, make_context, run_in_layout, temp_project, uses

SPHINX = {"docs/conf.py": "project = 'Shop'\nextensions = ['myst_parser']\n", "docs/index.rst": "Shop\n====\n"}
DOCUSAURUS = {"docusaurus.config.js": "module.exports = { title: 'Shop', onBrokenLinks: 'throw' };\n"}
HUGO = {"hugo.toml": 'baseURL = "https://shop.example.com/"\ntitle = "Shop"\n'}
JEKYLL = {"_config.yml": "title: Shop\n", "_posts/2026-01-01-prices.md": "---\ntitle: Prices\n---\n"}
# vite's docs/: a VitePress site, configured in .vitepress/config.ts.
VITEPRESS = {
    "docs/.vitepress/config.ts": "export default { title: 'Shop' }\n",
    "docs/index.md": "# Shop\n",
    "docs/package.json": '{"scripts": {"docs-build": "vitepress build"}}\n',
}


def _run_on(selected: Check, files: Mapping[str, str]) -> Result:
    """`selected` for the documentation site in a project of `files`, beside any language its configuration is."""
    with temp_project(files) as root:
        result = selected.run(make_context(root))
    place = next((found for found in result.places if found.ecosystem == DOCUMENTATION.label), None)
    return result if place is None else place.result


class RecognitionTests(unittest.TestCase):
    def test_each_generator_is_told_by_its_configuration(self) -> None:
        cases = (
            ({"mkdocs.yml": MKDOCS, **PAGES}, "MkDocs"),
            (SPHINX, "Sphinx"),
            (DOCUSAURUS, "Docusaurus"),
            ({"book.toml": BOOK}, "mdBook"),
            (HUGO, "Hugo"),
            (JEKYLL, "Jekyll"),
            ({"_config.yml": "remote_theme: just-the-docs/just-the-docs\n", "index.md": "# Shop\n"}, "Jekyll"),
            (VITEPRESS, "VitePress"),
        )
        for files, generator in cases:
            with self.subTest(generator=generator), temp_project(files) as root:
                structure = make_context(root).structure
                self.assertIn(generator, structure.formats)
                self.assertEqual(structure.recognised_by["Documentation site"], ("content",))
        # Prose alone, or a conf.py or _config.yml of something else, is no documentation site.
        not_sites = (
            {"README.md": "# Shop\n", "docs/guide.md": "# Guide\n"},
            {"conf.py": "DEBUG = False\n"},
            {"_config.yml": "debug: false\n"},
        )
        for files in not_sites:
            with self.subTest(files=files), temp_project(files) as root:
                self.assertFalse(make_context(root).structure.formats & GENERATORS)
        self.assertEqual((DOCUMENTATION.kind, DOCUMENTATION.toolchain), ("format", None))

    def test_a_site_of_vendored_code_is_not_the_project_s(self) -> None:
        """Upstream #788: EnergyPlus vendors googletest with its Jekyll site, and was asked to build it strictly."""
        code = {"src/a.cpp": "int main() { return 0; }\n"}
        for prefix in ("third_party/gtest/docs/", "vendor/lib/"):
            for site, generator in ((JEKYLL, "Jekyll"), (SPHINX, "Sphinx"), (HUGO, "Hugo")):
                vendored = {f"{prefix}{path}": text for path, text in site.items()}
                with self.subTest(prefix=prefix, generator=generator), temp_project({**code, **vendored}) as root:
                    context = make_context(root)
                    self.assertFalse(context.structure.formats & GENERATORS)
                    places = [place.ecosystem for place in warnings_as_errors.run(context).places]
                    self.assertNotIn(DOCUMENTATION.label, places)

    def test_the_project_s_own_site_beside_vendored_code_is_found(self) -> None:
        files = {**JEKYLL, "third_party/gtest/g.cc": "int g() { return 0; }\n"}
        with temp_project(files) as root:
            self.assertIn("Jekyll", make_context(root).structure.formats)

    def test_a_jekyll_site_needs_a_page_besides_its_configuration(self) -> None:
        """A theme-only _config.yml with no page is no site (flutter_expandable_table).

        A page is the site's index file, or a Markdown or HTML file with front matter in the site.
        """
        theme = {"_config.yml": "theme: jekyll-theme-hacker\n", "README.md": "# Table\n", "docs/notes.md": "# Notes\n"}
        not_sites = (
            theme,
            {**theme, ".github/ISSUE_TEMPLATE/bug.md": "---\nname: Bug\n---\n", "_layouts/a.html": "---\n---\n"},
            {"docs/_config.yml": "theme: minima\n", "about.md": "---\ntitle: About\n---\n"},  # a page outside it
            {**theme, "example/web/index.html": "<html></html>\n"},  # Flutter's web runner: no index of the site's
        )
        for files in not_sites:
            with self.subTest(files=files), temp_project(files) as root:
                self.assertFalse(make_context(root).structure.formats & GENERATORS)
        sites = (
            {**theme, "index.md": "# Table\n"},
            {**theme, "docs/about.md": "---\ntitle: About\n---\n# About\n"},
            {"docs/_config.yml": "theme: minima\n", "docs/index.html": "<h1>Table</h1>\n"},
        )
        for files in sites:
            with self.subTest(files=files), temp_project(files) as root:
                self.assertIn("Jekyll", make_context(root).structure.formats)

    def test_ci_usage(self) -> None:
        for text in (
            "mkdocs build --strict",
            "sphinx-build -W docs out",
            "hugo --minify",
            "uses: peaceiris/actions-hugo@v3",
        ):
            with self.subTest(text=text):
                self.assertTrue(uses(DOCUMENTATION, text))
        self.assertFalse(uses(DOCUMENTATION, "npm test"))


class MkDocsTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_in_layout(self, "MkDocs site", selected, files)

    def test_the_build_is_the_test_and_strict_makes_warnings_errors(self) -> None:
        for line in ("mkdocs build", "mkdocs gh-deploy --force", "pipx run mkdocs build"):
            with self.subTest(line=line):
                self.assertEqual(self._run(tests_run, ci(line)).status, Status.PASS)
        self.assertEqual(
            self._run(tests_run, github_action("mhausenblas/mkdocs-deploy-gh-pages@master")).status, Status.PASS
        )
        self.assertEqual(self._run(tests_run, ci("mkdocs serve")).status, Status.FAIL)
        for line in ("mkdocs build --strict", "mkdocs build -s"):
            with self.subTest(line=line):
                self.assertEqual(
                    self._run(warnings_as_errors, ci(line)),
                    Result.passed("warnings are treated as errors with mkdocs build --strict"),
                )
        self.assertEqual(self._run(warnings_as_errors, ci("mkdocs build")).status, Status.FAIL)

    def test_the_prose_linters_analyse(self) -> None:
        for files, tool in (
            (ci("markdownlint-cli2 docs/**/*.md"), "markdownlint"),
            (ci("markdownlint docs"), "markdownlint"),
            (github_action("DavidAnson/markdownlint-cli2-action@v25", globs="docs/**/*.md"), "markdownlint"),
            ({".vale.ini": "MinAlertLevel = suggestion\n", **ci("vale docs")}, "vale (.vale.ini)"),
            ({".vale.ini": "", **github_action("errata-ai/vale-action@v3", files="docs")}, "vale (.vale.ini)"),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(static_analysis, files), Result.passed(f"{tool} runs"))
        configured = {".markdownlint.yaml": "default: true\n", **ci("markdownlint-cli2 .")}
        self.assertEqual(
            self._run(static_analysis, configured), Result.passed("markdownlint (.markdownlint.yaml) runs")
        )
        # vale needs its .vale.ini; without it, it runs nothing.
        self.assertEqual(self._run(static_analysis, ci("vale docs")).status, Status.WARN)
        self.assertEqual(self._run(static_analysis, ci("mkdocs build")).status, Status.FAIL)

    def test_vitepress_builds_its_site_and_leaves_its_output(self) -> None:
        """`vitepress build` renders a VitePress site, whose output and cache under .vitepress/ are to be ignored."""
        built = _run_on(tests_run, {**VITEPRESS, **ci("cd docs && npm run docs-build")})
        self.assertEqual(built.status, Status.PASS, built)
        unbuilt = _run_on(tests_run, {**VITEPRESS, **ci("echo docs")})
        self.assertEqual(unbuilt.status, Status.FAIL, unbuilt)
        ignored = _run_on(vcs_ignore, {**VITEPRESS, ".gitignore": "node_modules/\n"})
        self.assertIn(".vitepress/dist", " ".join((ignored.message, *ignored.details)))

    def test_a_vitepress_theme_is_product_code(self) -> None:
        """A VitePress theme's TypeScript is the site's code, and docs are product (docs/rules.md section 3): it needs a
        type checker."""
        files = {
            "pyproject.toml": "[project]\nname = 'shop'\n",
            "shop.py": "",
            "docsv/.vitepress/config.ts": "export default {}\n",
            "docsv/.vitepress/theme/versions.ts": "export const v = 1\n",
            "docsv/index.md": "# Shop\n",
            **ci("mypy shop.py"),
        }
        with temp_project(files) as root:
            result = type_checking.run(make_context(root))
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("TypeScript: no type checker runs", result.message)

    def test_spell_checkers_and_sphinx_lint_analyse(self) -> None:
        """codespell, markdownlint-cli via `npm exec`, and sphinx-lint on a Sphinx site lint prose (upstream #280)."""
        for files, tool in (
            (ci("codespell docs README.md"), "codespell"),
            # A script running aspell over the chapters.
            (ci("aspell --lang=en_US --mode=markdown list < src/ch01.md"), "aspell"),
            (ci("npm exec --yes -- markdownlint-cli README.md docs/"), "markdownlint"),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(static_analysis, files), Result.passed(f"{tool} runs"))
        sphinx = _run_on(static_analysis, {**SPHINX, **ci("sphinx-lint --enable=default-role docs")})
        self.assertEqual(sphinx, Result.passed("sphinx-lint runs"))
        # sphinx-lint reads reStructuredText: it checks no MkDocs site.
        self.assertEqual(self._run(static_analysis, ci("sphinx-lint docs")).status, Status.FAIL)

    def test_read_the_docs_builds_the_site_its_configuration_describes(self) -> None:
        """`.readthedocs.yaml` builds Sphinx (`-W` with `fail_on_warning`), MkDocs, or `build: commands:` (#280)."""
        sphinx = "version: 2\nsphinx:\n  configuration: docs/conf.py\n  fail_on_warning: true\n"
        self.assertEqual(_run_on(tests_run, {**SPHINX, ".readthedocs.yaml": sphinx}).status, Status.PASS)
        self.assertEqual(
            _run_on(warnings_as_errors, {**SPHINX, ".readthedocs.yaml": sphinx}),
            Result.passed("warnings are treated as errors with sphinx-build -W"),
        )
        lenient = "version: 2\nsphinx:\n  configuration: docs/conf.py\n"
        self.assertEqual(_run_on(warnings_as_errors, {**SPHINX, ".readthedocs.yml": lenient}).status, Status.FAIL)
        mkdocs = "version: 2\nmkdocs:\n  configuration: mkdocs.yml\n  fail_on_warning: true\n"
        self.assertEqual(
            self._run(warnings_as_errors, {".readthedocs.yaml": mkdocs}),
            Result.passed("warnings are treated as errors with mkdocs build --strict"),
        )
        commands = "version: 2\nbuild:\n  commands:\n    - mkdocs build --site-dir $READTHEDOCS_OUTPUT/html\n"
        self.assertEqual(self._run(tests_run, {".readthedocs.yaml": commands}).status, Status.PASS)

    def test_read_the_docs_runs_the_jobs_of_its_build_steps(self) -> None:
        """A `build: jobs: build: html:` line replaces Read the Docs' build; other jobs still run (upstream #487)."""
        html = "uv run --group docs sphinx-build -W -b dirhtml docs $READTHEDOCS_OUTPUT/html"
        steps = f"    install:\n      - pip install sphinx\n      - 42\n    build:\n      html:\n        - {html}\n"
        jobs = f"version: 2\nbuild:\n  jobs:\n{steps}"
        self.assertEqual(
            _run_on(warnings_as_errors, {**SPHINX, ".readthedocs.yaml": jobs}),
            Result.passed("warnings are treated as errors with sphinx-build -W"),
        )
        # Only formats with their own build step are replaced: the HTML is still Read the Docs' build.
        pdf = "    build:\n      pdf:\n        - make latexpdf\n"
        strict = f"version: 2\nsphinx:\n  fail_on_warning: true\nbuild:\n  jobs:\n    pre_build: make api\n{pdf}"
        self.assertEqual(_run_on(warnings_as_errors, {**SPHINX, ".readthedocs.yaml": strict}).status, Status.PASS)
        lenient = jobs.replace(" -W", "")
        self.assertEqual(_run_on(warnings_as_errors, {**SPHINX, ".readthedocs.yaml": lenient}).status, Status.FAIL)
        # A configuration that is no mapping describes no build.
        self.assertEqual(_run_on(warnings_as_errors, {**SPHINX, ".readthedocs.yaml": "- 1\n"}).status, Status.FAIL)

    def test_the_built_site_is_ignored_and_never_committed(self) -> None:
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "site/\n"}).status, Status.PASS)
        result = self._run(vcs_ignore, {".gitignore": "*.log\n"})
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("site/", " ".join((result.message, *result.details)))
        self.assertEqual(
            self._run(committed_artifacts, {"site/index.html": "<title>Shop</title>\n"}).status, Status.FAIL
        )


class OtherGeneratorTests(unittest.TestCase):
    def test_each_generators_build_strict_switch_and_output(self) -> None:
        cases = (
            ({"book.toml": BOOK}, "mdbook build", None, "book/"),
            (HUGO, "hugo --minify", "hugo --minify --panicOnWarning", "public/"),
            (JEKYLL, "bundle exec jekyll build", "bundle exec jekyll build --strict_front_matter", "_site/"),
            (SPHINX, "sphinx-build docs docs/_build", "sphinx-build -nW docs docs/_build", "_build/"),
            (DOCUSAURUS, "docusaurus build", None, "build/"),
        )
        for files, build, strict, output in cases:
            with self.subTest(files=files):
                self.assertEqual(_run_on(tests_run, {**files, **ci(build)}).status, Status.PASS)
                self.assertIn(output, " ".join(_run_on(vcs_ignore, {**files, ".gitignore": "*.log\n"}).details))
                if strict is not None:
                    self.assertEqual(_run_on(warnings_as_errors, {**files, **ci(strict)}).status, Status.PASS)
                    self.assertEqual(_run_on(warnings_as_errors, {**files, **ci(build)}).status, Status.FAIL)

    def test_hugo_builds_only_when_it_builds_and_docusaurus_throws_on_broken_links(self) -> None:
        for line, status in (("hugo", Status.PASS), ("hugo build", Status.PASS), ("hugo server -D", Status.FAIL)):
            with self.subTest(line=line):
                self.assertEqual(_run_on(tests_run, {**HUGO, **ci(line)}).status, status)
        self.assertEqual(_run_on(warnings_as_errors, {**DOCUSAURUS, **ci("docusaurus build")}).status, Status.PASS)
        lax = {"docusaurus.config.js": "module.exports = { title: 'Shop', onBrokenLinks: 'warn' };\n"}
        self.assertEqual(_run_on(warnings_as_errors, {**lax, **ci("docusaurus build")}).status, Status.FAIL)
        pages = github_action("sphinx-notes/pages@v3", sphinx_build_options="-W --keep-going")
        self.assertEqual(_run_on(tests_run, {**SPHINX, **pages}).status, Status.PASS)
        self.assertEqual(_run_on(warnings_as_errors, {**SPHINX, **pages}).status, Status.PASS)
        # mdBook has no strict switch: the check does not apply to it.
        self.assertEqual(_run_on(warnings_as_errors, {"book.toml": BOOK, **ci("mdbook build")}).status, Status.SKIP)


class ReadTheDocsCommandTests(unittest.TestCase):
    def test_the_command_read_the_docs_runs_for_each_generator(self) -> None:
        strict = {"configuration": "site/mkdocs.yml", "fail_on_warning": True}
        self.assertEqual(
            _generator({"mkdocs": strict}),
            ("mkdocs", ("mkdocs", "build", "--config-file", "site/mkdocs.yml", "--strict")),
        )
        self.assertEqual(_generator({"mkdocs": {}}), ("mkdocs", ("mkdocs", "build")))
        sphinx = {"configuration": "doc/conf.py", "fail_on_warning": True}
        html = ("sphinx-build", "-b", "html")
        self.assertEqual(_generator({"sphinx": sphinx}), ("sphinx", (*html, "-W", "doc", "_readthedocs/html")))
        self.assertEqual(_generator({}), ("sphinx", (*html, "docs", "_readthedocs/html")))
