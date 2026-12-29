"""The documentation-site profile: six generators, the build as tests, the strict build, prose linters, outputs."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from emptyproof.about import about
from emptyproof.checks.committed_artifacts import committed_artifacts
from emptyproof.checks.coverage import coverage
from emptyproof.checks.static_analysis import static_analysis
from emptyproof.checks.tests_run import tests_run
from emptyproof.checks.type_checking import type_checking
from emptyproof.checks.vcs_ignore import vcs_ignore
from emptyproof.checks.warnings_as_errors import warnings_as_errors
from emptyproof.ci.read_the_docs import _generator
from emptyproof.core import Check, Project, Result, Status
from emptyproof.ecosystems.documentation import DOCUMENTATION, GENERATORS, site_code, site_code_unread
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

    def test_a_vitepress_theme_is_the_sites_auxiliary_code(self) -> None:
        """A VitePress theme's TypeScript is the site's code: auxiliary, still asked a type checker, its FAIL a FAIL
        (docs/rules.md section 3, #714)."""
        files = {
            "pyproject.toml": "[project]\nname = 'shop'\n",
            "shop.py": "x = 1\n" * 6,
            "docsv/.vitepress/config.ts": "export default {}\n",
            "docsv/.vitepress/theme/versions.ts": "export const v = 1\n",
            "docsv/index.md": "# Shop\n",
            **ci("mypy shop.py"),
        }
        with temp_project(files) as root:
            result = type_checking.run(make_context(root))
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("TypeScript (auxiliary: Documentation site): no type checker runs", result.message)

    def test_the_sites_code_shows_tests_run_as_not_asked(self) -> None:
        """A MkDocs hook beside the product's Python is the site's code: tests-run is not asked of it, and says so
        (docs/rules.md section 3, #714)."""
        files = {
            "pyproject.toml": "[project]\nname = 'shop'\n",
            "shop.py": "x = 1\n" * 9,
            "test_shop.py": "def test_a():\n    assert 1\n",
            "mkdocs.yml": "site_name: Shop\nhooks:\n  - docs/hooks.py\n",
            "docs/hooks.py": "y = 1\n",
            "docs/index.md": "# Shop\n",
            **ci("pytest", "mkdocs build --strict"),
        }
        with temp_project(files) as root:
            places = tests_run.run(make_context(root)).places
        said = [
            (place.auxiliary, place.result.status, place.result.message)
            for place in places
            if place.ecosystem == "Python"
        ]
        self.assertEqual(
            said[1:], [(("Documentation site",), Status.SKIP, "not asked of the documentation site's code")]
        )

    def test_the_sites_code_alone_in_its_language_shows_tests_run_and_coverage_as_not_asked(self) -> None:
        """A Rust project's MkDocs hook is its only Python: still the site's code, shown as SKIP (#714)."""
        files = {
            "Cargo.toml": "[package]\nname = 'shop'\nversion = '0.1.0'\nedition = '2021'\n",
            "src/main.rs": "fn main() {}\n" * 9,
            "mkdocs.yml": "site_name: Shop\nhooks:\n  - docs/hooks.py\n",
            "docs/hooks.py": "y = 1\n",
            "docs/index.md": "# Shop\n",
            **ci("cargo test", "mkdocs build --strict"),
        }
        for check in (tests_run, coverage):
            with self.subTest(check=check.name), temp_project(files) as root:
                places = check.run(make_context(root)).places
                said = [(place.auxiliary, place.result.message) for place in places if place.ecosystem == "Python"]
                self.assertEqual(said, [(("Documentation site",), "not asked of the documentation site's code")])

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


def _site_code(files: Mapping[str, str]) -> list[str]:
    with temp_project(dict(files)) as root:
        return sorted(site_code(make_context(root).project))


class SiteCodeTests(unittest.TestCase):
    """Code the site's configuration is or names is the site's: auxiliary (docs/rules.md section 3, #714)."""

    def test_a_vendored_site_is_not_the_projects(self) -> None:
        files = {
            "mkdocs.yml": "site_name: Shop\n",
            "docs/index.md": "",
            "third_party/lib/mkdocs.yml": "site_name: Lib\n",
        }
        self.assertEqual(_site_code({**files, "third_party/lib/docs/index.md": ""}), ["mkdocs.yml"])

    def test_mkdocs_hooks_are_the_sites(self) -> None:
        files = {"mkdocs.yml": "site_name: Shop\nhooks:\n  - docs/hooks.py\n", "docs/hooks.py": "", "docs/index.md": ""}
        self.assertEqual(_site_code(files), ["docs/hooks.py", "mkdocs.yml"])

    def test_sphinx_extensions_on_its_path_and_static_files_are_the_sites(self) -> None:
        """`sys.path` often holds the product for autodoc: only the extensions found on it are the site's."""
        conf = (
            "import os, sys\n"
            "sys.path.insert(0, os.path.abspath('_ext'))\n"
            "sys.path.insert(0, os.path.abspath('..'))\n"
            "extensions = ['sphinx.ext.autodoc', 'shop_roles']\n"
            "html_static_path = ['_static']\n"
            "html_js_files = ['custom.js']\n"
        )
        files = {
            "docs/conf.py": conf,
            "docs/index.rst": "Shop\n====\n",
            "docs/_ext/shop_roles.py": "",
            "docs/_static/custom.js": "",
            "shop/__init__.py": "",
        }
        self.assertEqual(_site_code(files), ["docs/_ext/shop_roles.py", "docs/_static", "docs/conf.py"])

    def test_a_sphinx_extension_may_be_a_dotted_module_or_a_package(self) -> None:
        """`exts.roles` is `exts/roles.py`; a package's extension is its folder; a root conf.py adding `.` finds them
        beside it."""
        conf = "import sys\nsys.path.append('.')\nextensions = ['exts.roles', 'shop_theme']\n"
        files = {
            "conf.py": conf,
            "index.rst": "Shop\n====\n",
            "exts/roles.py": "",
            "shop_theme/__init__.py": "",
            "shop_theme/layout.py": "",
        }
        self.assertEqual(_site_code(files), ["conf.py", "exts/roles.py", "shop_theme"])

    def test_a_folder_beside_conf_py_is_found_however_it_is_spelt(self) -> None:
        """The usual spellings of a folder relative to conf.py: `os.path` calls on `__file__`, or pathlib (#714)."""
        spellings = (
            "os.path.join(os.path.dirname(__file__), '_ext')",
            "os.path.abspath(os.path.join(os.path.dirname(__file__), '_ext'))",
            "os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '_ext'))",
            "str(Path(__file__).parent / '_ext')",
            "str(Path(__file__).resolve().parent.joinpath('_ext'))",
            "str(pathlib.Path('_ext').resolve())",
            "os.path.join(os.path.dirname(__file__), '..', 'docs', '_ext')",
        )
        for spelling in spellings:
            with self.subTest(spelling=spelling):
                imports = "import os, sys, pathlib\nfrom pathlib import Path\n"
                conf = f"{imports}sys.path.insert(0, {spelling})\nextensions = ['roles']\n"
                files = {"docs/conf.py": conf, "docs/index.rst": "Shop\n====\n", "docs/_ext/roles.py": ""}
                self.assertEqual(_site_code(files), ["docs/_ext/roles.py", "docs/conf.py"])

    def test_a_conf_py_that_does_not_parse_says_so(self) -> None:
        """An unparsed conf.py names no extension, so they stay product, and the report says why (#714)."""
        files = {
            "docs/conf.py": "import sys\nsys.path.insert(0, '_ext')\nprint 'old'\nextensions = ['roles']\n",
            "docs/index.rst": "Shop\n====\n",
            "docs/_ext/roles.py": "",
        }
        self.assertEqual(_site_code(files), ["docs/conf.py"])
        with temp_project(files) as root:
            details = about(make_context(root))
        found = [detail for detail in details if detail.subject.endswith("'s code")]
        reason = "Missing parentheses in call to 'print'. Did you mean print(...)?, line 3"
        self.assertEqual(
            [(detail.group, detail.data) for detail in found],
            [("Named code", {"path": "docs/conf.py", "reason": reason})],
        )
        said = [(detail.subject, detail.text) for detail in found]
        self.assertEqual(
            said,
            [
                (
                    "Documentation site's code",
                    "docs/conf.py does not parse (Missing parentheses in call to 'print'. Did you mean print(...)?, "
                    "line 3): the code it loads is product",
                )
            ],
        )

    def test_mkdocs_hooks_are_read_beside_a_python_tag(self) -> None:
        """#714: Material's emoji setting names a Python object (`!!python/name:`); the file still parses."""
        config = (
            "site_name: Shop\nhooks:\n  - hooks.py\nmarkdown_extensions:\n  - pymdownx.emoji:\n"
            "      emoji_index: !!python/name:material.extensions.emoji.twemoji\n"
        )
        files = {"mkdocs.yml": config, "hooks.py": "", "docs/index.md": "# Shop\n"}
        self.assertEqual(_site_code(files), ["hooks.py", "mkdocs.yml"])

    def test_a_mkdocs_yml_that_does_not_parse_says_so(self) -> None:
        """#714: as for conf.py, its hooks stay product and the report says why."""
        files = {"mkdocs.yml": "site_name: Shop\nhooks: [hooks.py\n", "hooks.py": "", "docs/index.md": "# Shop\n"}
        self.assertEqual(_site_code(files), ["mkdocs.yml"])
        with temp_project(files) as root:
            details = about(make_context(root))
        said = [detail.text for detail in details if detail.subject.endswith("'s code")]
        self.assertEqual(len(said), 1, said)
        self.assertTrue(said[0].startswith("mkdocs.yml does not parse ("), said)
        self.assertTrue(said[0].endswith("): the code it loads is product"), said)
        self.assertNotIn("(None)", said[0])
        # Another project's site is not this one's.
        vendored = {"third_party/lib/mkdocs.yml": "site_name: Lib\nhooks: [h.py\n", "third_party/lib/docs/i.md": ""}
        with temp_project({**files, **vendored}) as root:
            self.assertEqual([path for path, _ in site_code_unread(Project(root))], ["mkdocs.yml"])

    def test_only_calls_that_keep_a_folder_give_one(self) -> None:
        """#714: `.parent` and `os.path.dirname` give conf.py's folder only of `__file__`; `.absolute()` keeps a folder;
        another method, a part not spelt out, or `__file__` itself gives none."""
        index = {"docs/index.rst": "Shop\n====\n"}
        for added, found in (
            ("pathlib.Path('_ext').parent", []),
            ("os.path.dirname('_ext/x')", []),
            ("'_ext'.upper()", []),
            ("os.path.join(somewhere, '_ext')", []),
            ("pathlib.Path('_ext').absolute()", ["docs/_ext/roles.py"]),
            ("__file__", []),
            ("ext()", []),
        ):
            with self.subTest(added=added):
                conf = f"import os, pathlib, sys\nsys.path.insert(0, {added})\nextensions = ['roles']\n"
                files = {"docs/conf.py": conf, **index, "docs/roles.py": "", "docs/_ext/roles.py": ""}
                files["docs/__file__/roles.py"] = ""
                self.assertEqual([path for path in _site_code(files) if path != "docs/conf.py"], found)

    def test_only_a_literal_folder_added_to_sys_path_is_searched(self) -> None:
        """A list's `insert`, a folder in a variable or a non-string constant add no folder to search."""
        conf = (
            "import sys\n"
            "paths = []\n"
            "paths.insert(0, '_ext')\n"
            "here = '_ext'\n"
            "sys.path.insert(0, here)\n"
            "sys.path.insert(0, 3)\n"
            "sys.path.insert(0, str(here))\n"
            "extensions = ['roles']\n"
        )
        files = {"docs/conf.py": conf, "docs/index.rst": "Shop\n====\n", "docs/_ext/roles.py": ""}
        self.assertEqual(_site_code(files), ["docs/conf.py"])

    def test_sphinx_reads_only_the_literal_strings_of_a_list(self) -> None:
        """A name among the extensions, or extensions given as one string, names no extension found."""
        files = {"docs/index.rst": "Shop\n====\n", "docs/_ext/roles.py": "", "docs/_static/x.css": ""}
        path = "import sys\nsys.path.insert(0, '_ext')\n"
        listed = {**files, "docs/conf.py": path + "EXTRA = 'x'\nextensions = ['roles', EXTRA]\n"}
        self.assertEqual(_site_code(listed), ["docs/_ext/roles.py", "docs/conf.py"])
        alone = {**files, "docs/conf.py": path + "extensions = 'roles'\nhtml_static_path = '_static'\n"}
        self.assertEqual(_site_code(alone), ["docs/conf.py"])

    def test_mkdocs_hooks_are_relative_to_its_configuration(self) -> None:
        files = {
            "docs/mkdocs.yml": "site_name: Shop\nhooks:\n  - hooks.py\n",
            "docs/hooks.py": "",
            "docs/docs/a.md": "",
        }
        self.assertEqual(_site_code(files), ["docs/hooks.py", "docs/mkdocs.yml"])

    def test_a_mkdocs_configuration_that_is_no_mapping_names_no_hooks(self) -> None:
        self.assertEqual(_site_code({"mkdocs.yml": "- hooks\n", "hooks": "", "docs/a.md": ""}), ["mkdocs.yml"])

    def test_jekyll_plugins_are_beside_its_configuration(self) -> None:
        files = {"docs/_config.yml": "title: Shop\n", "docs/_posts/2026-01-01-a.md": "---\ntitle: A\n---\n"}
        files["docs/_plugins/tags.rb"] = ""
        self.assertEqual(_site_code({**files, "_plugins/other.rb": ""}), ["docs/_config.yml", "docs/_plugins"])

    def test_what_a_hugo_build_copies_or_loads_is_the_sites(self) -> None:
        """#979: `static/`, `assets/` (Hugo Pipes) and `themes/`, beside the configuration; a folder holding nothing,
        and one of the same name elsewhere, are not the site's."""
        files = {"site/hugo.toml": "title = 'Shop'\n", "site/content/_index.md": "# Shop\n", "site/layouts/a.html": ""}
        files |= {"site/static/theme.js": "", "site/assets/main.js": "", "site/themes/t/static/t.js": ""}
        self.assertEqual(
            _site_code({**files, "static/app.js": "", "site/data/x.json": "{}"}),
            ["site/assets", "site/hugo.toml", "site/static", "site/themes"],
        )
        self.assertEqual(_site_code({"hugo.toml": "", "content/_index.md": "# Shop\n"}), ["hugo.toml"])

    def test_a_hugo_configuration_folder_is_in_the_sites_root(self) -> None:
        """`config/_default/hugo.toml`: the folders are beside `config/`, not beside the file."""
        pages = {"content/_index.md": "# Shop\n", "static/app.js": "", "config/_default/static/no.js": ""}
        for root in ("", "site/"):
            files = {root + name: text for name, text in pages.items()}
            files |= {f"{root}config/_default/hugo.toml": "title = 'Shop'\n", f"{root}config/production/hugo.toml": ""}
            expected = [f"{root}config/_default/hugo.toml", f"{root}config/production/hugo.toml", f"{root}static"]
            self.assertEqual(_site_code(files), expected, root)
        nested = {
            "docs/config/hugo.toml": "title = 'Shop'\n",
            "docs/content/_index.md": "",
            "docs/config/static/a.js": "",
        }
        self.assertEqual(_site_code(nested), ["docs/config/hugo.toml", "docs/config/static"])

    def test_a_hugo_site_s_static_script_is_auxiliary(self) -> None:
        """#979: a theme script beside a product is the site's code, asked what auxiliary code is."""
        files = {"pyproject.toml": "[project]\nname = 'shop'\n", "shop.py": "x = 1\n" * 20, **ci("ruff check shop.py")}
        files |= {"site/hugo.toml": "title = 'Shop'\n", "site/content/_index.md": "# Shop\n"}
        with temp_project({**files, "site/static/theme.js": "document.body.dataset.theme = 'dark';\n"}) as root:
            result = static_analysis.run(make_context(root))
        self.assertIn("JavaScript (auxiliary: Documentation site): no static analyzer runs", result.message)

    def test_what_other_generators_copy_is_the_sites(self) -> None:
        """#979: Docusaurus's `static/`, Jekyll's `assets/`, VitePress's `public/` and mdBook's `theme/`."""
        for files, expected in (
            ({**DOCUSAURUS, "static/js/a.js": ""}, ["docusaurus.config.js", "static"]),
            (
                {"_config.yml": "title: Shop\n", "_posts/2026-01-01-a.md": "---\ntitle: A\n---\n", "assets/a.js": ""},
                ["_config.yml", "assets"],
            ),
            ({**VITEPRESS, "docs/public/a.js": "", "public/b.js": ""}, ["docs/.vitepress", "docs/public"]),
            ({"book.toml": "[book]\n", "src/SUMMARY.md": "# S\n", "theme/book.js": ""}, ["book.toml", "theme"]),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(_site_code(files), expected)

    def test_mkdocs_extra_javascript_is_the_sites(self) -> None:
        """#979: each local script, in `docs_dir`, as a path or a mapping's `path`; a URL is no file of the site's."""
        config = "docs_dir: site\nextra_javascript:\n  - js/a.js\n  - path: js/b.mjs\n  - https://cdn.example/c.js\n"
        files = {"mkdocs.yml": config, "site/index.md": "# Shop\n", "site/js/a.js": "", "site/js/b.mjs": ""}
        self.assertEqual(_site_code(files), ["mkdocs.yml", "site/js/a.js", "site/js/b.mjs"])
        files = {"d/mkdocs.yml": "extra_javascript: [x.js, 3]\n", "d/docs/index.md": "# Shop\n"}
        self.assertEqual(_site_code(files), ["d/docs/x.js", "d/mkdocs.yml"])
        # A `docs_dir` that is no folder name places no script.
        files = {"mkdocs.yml": "docs_dir: 3\nextra_javascript: [x.js]\n", "docs/index.md": "# Shop\n"}
        self.assertEqual(_site_code(files), ["mkdocs.yml"])

    def test_a_sphinx_package_extension_in_a_folder_is_that_folder(self) -> None:
        conf = "import sys\nsys.path.insert(0, '_ext')\nextensions = ['shop_theme']\n"
        files = {"docs/conf.py": conf, "docs/index.rst": "Shop\n====\n", "docs/_ext/shop_theme/__init__.py": ""}
        self.assertEqual(_site_code({**files, "shop_theme/__init__.py": ""}), ["docs/_ext/shop_theme", "docs/conf.py"])

    def test_a_vitepress_site_s_data_loaders_are_its_own(self) -> None:
        """Data loaders outside the site's folder are not its code."""
        files = {**VITEPRESS, "docs/posts.data.ts": "", "app/other.data.ts": ""}
        self.assertEqual(_site_code(files), ["docs/.vitepress", "docs/posts.data.ts"])

    def test_a_vitepress_site_at_the_root_has_its_data_loaders(self) -> None:
        files = {".vitepress/config.ts": "export default { title: 'Shop' }\n", "index.md": "# Shop\n"}
        self.assertEqual(
            _site_code({**files, "posts.data.ts": "", "docs/more.data.js": "", "app.ts": ""}),
            [".vitepress", "docs/more.data.js", "posts.data.ts"],
        )

    def test_vitepress_configuration_folder_and_data_loaders_are_the_sites(self) -> None:
        files = {**VITEPRESS, "docs/.vitepress/theme/index.ts": "", "docs/posts.data.ts": "", "docs/app.ts": ""}
        self.assertEqual(_site_code(files), ["docs/.vitepress", "docs/posts.data.ts"])

    def test_the_code_a_docusaurus_configuration_names_is_the_sites(self) -> None:
        """#714: its sidebars and local plugins, by path or module name; packages, pages and comments are not."""
        config = (
            "module.exports = {\n"
            "  presets: [['classic', {docs: {path: 'docs', sidebarPath: require.resolve('./sidebars.js')}}]],\n"
            "  plugins: ['./plugins/shop', '@docusaurus/plugin-ideal-image', \"./src/remark\"],\n"
            "  // plugins: ['./old.js'],\n"
            "};\n"
        )
        files = {
            "site/docusaurus.config.js": config,
            "site/sidebars.js": "",
            "site/plugins/shop/index.js": "",
            "site/src/remark.ts": "",
            "site/old.js": "",
            "site/docs/intro.md": "",
            "site/src/pages/index.js": "",
        }
        self.assertEqual(
            _site_code(files),
            ["site/docusaurus.config.js", "site/plugins/shop", "site/sidebars.js", "site/src/remark.ts"],
        )

    def test_a_docusaurus_path_resolves_as_node_resolves_it(self) -> None:
        """#714: `../` reaches outside the site; a file named as written is no code file; a missing one is nothing."""
        config = "module.exports = { plugins: ['../shared/plugin', './plain', './missing'] };\n"
        files = {
            "site/docusaurus.config.js": config,
            "shared/plugin/index.js": "",
            "site/plain": "",
            "site/plain.js": "",
        }
        self.assertEqual(_site_code(files), ["shared/plugin", "site/docusaurus.config.js"])

    def test_docusaurus_and_jekyll_configurations_and_jekyll_plugins_are_the_sites(self) -> None:
        self.assertEqual(_site_code(DOCUSAURUS), ["docusaurus.config.js"])
        self.assertEqual(_site_code({**JEKYLL, "_plugins/tags.rb": ""}), ["_config.yml", "_plugins"])

    def test_plain_markdown_and_hugo_have_no_code(self) -> None:
        self.assertEqual(_site_code({**HUGO, "content/a.md": ""}), ["hugo.toml"])
        self.assertEqual(_site_code({"docs/index.md": "# Shop\n"}), [])
