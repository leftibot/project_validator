"""Documentation sites (MkDocs, Sphinx, Docusaurus, mdBook, Hugo, Jekyll, VitePress), one format each, recognised by
the generator's configuration.

CI should build the site, fail on warnings (mdBook and VitePress cannot), lint the prose, check links, and keep the
built site out of git. A root docs/ of Markdown no generator renders is plain Markdown documentation, judged only on
links and prose linting (upstream #271).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import PurePosixPath

from emptyproof import policy_tables
from emptyproof.core import Context, Project
from emptyproof.ecosystems.javascript import SOURCE_SUFFIXES
from emptyproof.ecosystems.model import Ecosystem
from emptyproof.facts import Command, Fact, Facts, Origin, Setting, resolved
from emptyproof.facts.analysis import analysed, analyzer
from emptyproof.facts.arguments import has_option, option_values, program
from emptyproof.facts.expansion import Action
from emptyproof.facts.links import link_checker, links_checked
from emptyproof.facts.outputs import BuildOutput, directories, ignored_at_top_level
from emptyproof.facts.paths import directory_of, joined
from emptyproof.facts.practices import Practice, PracticeName, Requirement, Wording, always, requirement_reader
from emptyproof.facts.roles import role
from emptyproof.facts.settings import SettingsReader, file_reader, matched_settings
from emptyproof.facts.shell import split_words
from emptyproof.facts.suppressions import string_values
from emptyproof.facts.testing import TestFile, TestFiles, test_runner, tested, tests_of
from emptyproof.facts.tools import Run, Tool, defined_by, starts, when
from emptyproof.yaml_support import YamlError, loaded

MKDOCS, SPHINX, DOCUSAURUS, MDBOOK, HUGO, JEKYLL = "MkDocs", "Sphinx", "Docusaurus", "mdBook", "Hugo", "Jekyll"
VITEPRESS = "VitePress"
GENERATORS = frozenset({MKDOCS, SPHINX, DOCUSAURUS, MDBOOK, HUGO, JEKYLL, VITEPRESS})
# A docs/ of Markdown no generator renders (upstream #271): links and prose judged, nothing built.
MARKDOWN_DOCS = "Markdown documentation"
PROSE = GENERATORS | {MARKDOWN_DOCS}


def _only(generator: str) -> frozenset[str]:
    return frozenset({generator})


# --- Recognition: each generator's configuration --------------------------------------------------------------------

_CONFIGURATION = {
    MKDOCS: re.compile(r"(?:^|/)mkdocs\.ya?ml$"),
    SPHINX: re.compile(r"(?:^|/)conf\.py$"),
    DOCUSAURUS: re.compile(r"(?:^|/)docusaurus\.config\.[cm]?[jt]s$"),
    MDBOOK: re.compile(r"(?:^|/)book\.toml$"),
    HUGO: re.compile(r"(?:^|/)hugo\.(?:toml|ya?ml|json)$"),
    JEKYLL: re.compile(r"(?:^|/)_config\.ya?ml$"),
    VITEPRESS: re.compile(r"(?:^|/)\.vitepress/config\.[cm]?[jt]s$"),
}
# A conf.py is Sphinx's if it sets Sphinx up; a _config.yml is Jekyll's if it says so or has layouts, and the site has a
# page (#483: a theme alone is no site).
_SPHINX_SETTINGS = re.compile(r"^\s*(?:extensions|html_theme|master_doc|root_doc|project)\s*=", re.MULTILINE)
_JEKYLL_SETTINGS = re.compile(r"jekyll|^\s*(?:theme|remote_theme|markdown|permalink|baseurl):", re.MULTILINE | re.I)
_JEKYLL_DIRECTORIES = ("_posts/", "_layouts/", "_includes/")
# A Jekyll page: the root index, or a Markdown or HTML file starting with front matter, outside layout, include, data
# and output directories. Other files are copied as they are.
_JEKYLL_PAGES = (".md", ".markdown", ".html")
_JEKYLL_NOT_PAGES = frozenset({"_layouts", "_includes", "_sass", "_data", "_site"})
# The language of each generator's configuration file.
_WRITTEN_IN = {
    MKDOCS: frozenset({"YAML"}),
    SPHINX: frozenset({"Python"}),
    DOCUSAURUS: frozenset({"JavaScript", "TypeScript"}),
    MDBOOK: frozenset({"TOML"}),
    HUGO: frozenset({"TOML", "YAML", "JSON"}),
    JEKYLL: frozenset({"YAML"}),
    VITEPRESS: frozenset({"JavaScript", "TypeScript"}),
}


def _configures(project: Project, generator: str, path: str, files: list[str]) -> bool:
    if generator == SPHINX:
        return _SPHINX_SETTINGS.search(project.read_head(path)) is not None
    if generator == JEKYLL:
        return _jekyll_site(project, path, files)
    return True


def _jekyll_site(project: Project, path: str, files: list[str]) -> bool:
    """Whether the _config.yml at `path` configures a Jekyll site (see `_JEKYLL_SETTINGS`)."""
    base = directory_of(path)
    prefix = "" if base == "." else f"{base}/"
    site = [other[len(prefix) :] for other in files if other.startswith(prefix)]
    in_site = any(other.startswith(name) for other in site for name in _JEKYLL_DIRECTORIES)
    if not in_site and _JEKYLL_SETTINGS.search(project.read_head(path)) is None:
        return False
    return any(_jekyll_page(project, prefix, other) for other in site)


def _jekyll_page(project: Project, prefix: str, path: str) -> bool:
    """Whether `path`, in the site at `prefix`, is a page Jekyll renders."""
    relative = PurePosixPath(path)
    if not relative.name.endswith(_JEKYLL_PAGES) or _JEKYLL_NOT_PAGES.intersection(relative.parts):
        return False
    if len(relative.parts) == 1 and relative.name.startswith("index."):
        return True
    return project.read_head(f"{prefix}{path}", 64).partition("\n")[0].rstrip() == "---"


# VitePress's configuration is in a hidden directory (`docs/.vitepress/config.ts`).
_HIDDEN = frozenset({"**/.vitepress"})


# Root directories of plain documentation.
_DOCS_DIRECTORIES = ("docs", "doc", "documentation")
_MARKDOWN = (".md", ".markdown")


def _sites(project: Project, files: list[str]) -> list[tuple[str, str]]:
    return [
        (path, generator)
        for generator, pattern in _CONFIGURATION.items()
        for path in files
        if pattern.search(path) and _configures(project, generator, path, files)
    ]


def _plain_docs(files: list[str], sites: list[tuple[str, str]]) -> Iterator[tuple[str, str]]:
    """(path, MARKDOWN_DOCS) of the first Markdown file in each root docs directory no site renders."""
    rendered = [directory_of(path) for path, _ in sites]
    for directory in _DOCS_DIRECTORIES:
        if any(site in (".", directory) or site.startswith(f"{directory}/") for site in rendered):
            continue
        markdown = (path for path in files if path.startswith(f"{directory}/") and path.endswith(_MARKDOWN))
        if (found := next(markdown, None)) is not None:
            yield found, MARKDOWN_DOCS


def site_configurations(project: Project) -> Iterator[tuple[str, str]]:
    """(path, generator) of each site's configuration file, then of plain Markdown documentation. A site in vendored
    code is another project's (upstream #788)."""
    files = [path for path in project.files(hidden=_HIDDEN) if role(path) != "vendored"]
    sites = _sites(project, files)
    yield from sites
    yield from _plain_docs(files, sites)


# --- The site's code: what its configuration is or names (docs/rules.md section 3, #714) -----------------------------


def _mkdocs_code(project: Project, path: str, _files: list[str]) -> Iterator[str]:
    """MkDocs hooks, relative to the configuration, and its local scripts (`extra_javascript`, #979), in `docs_dir`."""
    config = loaded(project.read_text(path))
    config = config if isinstance(config, dict) else {}
    here = directory_of(path)
    yield from (joined(here, hook) for hook in _listed(config.get("hooks")) if isinstance(hook, str))
    docs = joined(here, docs_dir) if isinstance(docs_dir := config.get("docs_dir", "docs"), str) else None
    for script in _listed(config.get("extra_javascript")) if docs else ():
        named = script.get("path") if isinstance(script, dict) else script
        if isinstance(named, str) and not _REMOTE_SCRIPT.match(named):
            yield joined(docs, named)


def _listed(value: object) -> list[object]:
    return value if isinstance(value, list) else []


# A script MkDocs links to rather than copies: a URL.
_REMOTE_SCRIPT = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.IGNORECASE)


def _literals(node: ast.expr | None) -> list[str]:
    """The strings a list or tuple literal holds; none for anything else."""
    items = node.elts if isinstance(node, ast.List | ast.Tuple) else []
    return [item.value for item in items if isinstance(item, ast.Constant) and isinstance(item.value, str)]


def _sys_path(node: ast.AST) -> str | None:
    """The folder, relative to conf.py, a `sys.path.insert(0, ...)` or `.append(...)` adds, if it is spelt out."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args):
        return None
    if node.func.attr not in ("insert", "append") or ast.unparse(node.func.value) != "sys.path":
        return None
    found = _folder(node.args[-1])
    return None if found == _FILE else found


# conf.py itself, as `__file__` names it: its folder is `.`.
_FILE = "__file__"
# Calls that give back the folder they are given.
_SAME_FOLDER = frozenset({"os.path.abspath", "os.path.realpath", "os.path.normpath", "str", "Path", "pathlib.Path"})


def _folder(node: ast.expr) -> str | None:
    """The folder `node` spells, relative to conf.py: a string, or `os.path`/pathlib calls on strings and `__file__`
    (#714); None for anything else (a variable)."""
    match node:
        case ast.Constant(value=str() as folder):
            return folder
        case ast.Name(id="__file__"):
            return _FILE
        case ast.Attribute(value=value, attr="parent"):
            return "." if _folder(value) == _FILE else None
        case ast.BinOp(left=left, op=ast.Div(), right=right):
            return _folders((left, right))
        case ast.Call(func=func, args=args):
            return _called(func, args)
    return None


def _called(func: ast.expr, args: list[ast.expr]) -> str | None:
    """The folder a call gives: `_SAME_FOLDER`, `os.path.dirname(__file__)`, `os.path.join`, `.resolve()`,
    `.absolute()` and `.joinpath(...)`."""
    name = ast.unparse(func)
    if name in _SAME_FOLDER and len(args) == 1:
        return _folder(args[0])
    if name == "os.path.dirname" and len(args) == 1:
        return "." if _folder(args[0]) == _FILE else None
    if name == "os.path.join":
        return _folders(args)
    if isinstance(func, ast.Attribute) and func.attr in ("resolve", "absolute") and not args:
        return _folder(func.value)
    if isinstance(func, ast.Attribute) and func.attr == "joinpath":
        return _folders((func.value, *args))
    return None


def _folders(parts: Sequence[ast.expr]) -> str | None:
    """The folder `parts` spell joined, when each is a folder (not conf.py itself)."""
    found = [_folder(part) for part in parts]
    if not found or any(folder is None or folder == _FILE for folder in found):
        return None
    return str(PurePosixPath(*(folder for folder in found if folder is not None)))


def _parsed(project: Project, path: str) -> ast.Module | SyntaxError:
    """Sphinx's conf.py, parsed, or why it does not parse."""
    try:
        return ast.parse(project.read_text(path))
    except SyntaxError as error:
        return error


def site_code_unread(project: Project) -> Iterator[tuple[str, str]]:
    """Each Sphinx conf.py or mkdocs.yml that does not parse, and why: the code it names stays product (#714)."""
    files = [path for path in project.files(hidden=_HIDDEN) if role(path) != "vendored"]
    for path, generator in _sites(project, files):
        if generator == SPHINX and isinstance(error := _parsed(project, path), SyntaxError):
            yield path, f"{error.msg}, line {error.lineno}"
        if generator == MKDOCS and isinstance(problem := loaded(project.read_text(path)), YamlError):
            yield path, str(problem)


def _sphinx_code(project: Project, path: str, files: list[str]) -> Iterator[str]:
    """Sphinx's extensions found on the folders conf.py adds to `sys.path` (not the rest of those folders: often the
    product, for autodoc), and its static paths."""
    if isinstance(tree := _parsed(project, path), SyntaxError):
        return
    here = directory_of(path)
    folders = [joined(here, found) for node in ast.walk(tree) if (found := _sys_path(node))]
    assigned = {
        target.id: node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    known = set(files)
    for extension in _literals(assigned.get("extensions")):
        module = extension.replace(".", "/")
        for folder in folders:
            if (found := joined(folder, f"{module}.py")) in known:
                yield found
            if f"{(package := joined(folder, module))}/__init__.py" in known:
                yield package
    for static in _literals(assigned.get("html_static_path")):
        yield joined(here, static)


def _vitepress_code(_project: Project, path: str, files: list[str]) -> Iterator[str]:
    """VitePress's `.vitepress/` folder (its theme among it) and the site's data loaders (`*.data.ts`)."""
    folder = directory_of(path)
    yield folder
    site = directory_of(folder)
    prefix = "" if site == "." else f"{site}/"
    yield from (found for found in files if found.startswith(prefix) and _DATA_LOADER.search(found))


_DATA_LOADER = re.compile(r"\.data\.[cm]?[jt]s$")


def _docusaurus_code(project: Project, path: str, files: list[str]) -> Iterator[str]:
    """What the configuration names that resolves, as Node resolves a module, to the site's own code: its sidebars,
    its local plugins (a plugin's folder by its `index`) (#714). A package (`@docusaurus/...`) or folder of pages is
    none."""
    here, known = directory_of(path), set(files)
    for value in string_values(project.read_text(path), "JavaScript"):
        if value.startswith(("./", "../")) or value.endswith(SOURCE_SUFFIXES):
            yield from _module(joined(here, value), known)


def _module(named: str, known: set[str]) -> Iterator[str]:
    """The code file `named` is, as is or with a suffix added, or the folder whose `index` it is."""
    if found := [f"{named}{suffix}" for suffix in ("", *SOURCE_SUFFIXES) if f"{named}{suffix}" in known]:
        yield from (path for path in found[:1] if path.endswith(SOURCE_SUFFIXES))
    elif any(f"{named}/index{suffix}" in known for suffix in SOURCE_SUFFIXES):
        yield named


_SITE_CODE: Mapping[str, Callable[[Project, str, list[str]], Iterator[str]]] = {
    MKDOCS: _mkdocs_code,
    SPHINX: _sphinx_code,
    DOCUSAURUS: _docusaurus_code,
    VITEPRESS: _vitepress_code,
}
# The folders each generator's build copies or loads (policy/site_folders.toml).
_SITE_FOLDERS: Mapping[str, list[str]] = policy_tables.load("site_folders")["folders"]


# Hugo's configuration directory, in the site's root: `config/<environment>/hugo.toml`.
_HUGO_CONFIGURATION_DIRECTORY = re.compile(r"(?:^|/)config/[^/]+$")


def _site_folders(generator: str, path: str, files: list[str]) -> Iterator[str]:
    """Each folder `generator`'s build copies or loads, beside its configuration `path` (Hugo's configuration
    directory: beside that), that holds a file."""
    beside = directory_of(path)
    if generator == HUGO and _HUGO_CONFIGURATION_DIRECTORY.search(beside):
        beside = joined(beside, "../..")
    for folder in _SITE_FOLDERS.get(generator, ()):
        named = joined(beside, folder)
        if any(found.startswith(f"{named}/") for found in files):
            yield named


def site_code(project: Project) -> frozenset[str]:
    """The files and folders of each site's code: its configuration, and the code it names that its build loads."""
    files = [path for path in project.files(hidden=_HIDDEN) if role(path) != "vendored"]
    found: set[str] = set()
    for path, generator in _sites(project, files):
        found.add(path)
        found.update(_site_folders(generator, path, files))
        if (more := _SITE_CODE.get(generator)) is not None:
            found.update(more(project, path, files))
    # A file in a folder listed already is that folder's.
    return frozenset(path for path in found if not any(path.startswith(f"{folder}/") for folder in found))


DOCUMENTATION = Ecosystem(
    label="Documentation site",
    links={
        "Docusaurus": "https://docusaurus.io/",
        "Hugo": "https://gohugo.io/",
        "Jekyll": "https://jekyllrb.com/",
        "Markdown documentation": "https://commonmark.org/",
        "MkDocs": "https://www.mkdocs.org/",
        "Sphinx": "https://www.sphinx-doc.org/",
        "VitePress": "https://vitepress.dev/",
        "mdBook": "https://rust-lang.github.io/mdBook/",
    },
    kind="format",
    companion=re.compile("|".join(pattern.pattern for pattern in _CONFIGURATION.values())),
    languages=PROSE,
    locate=site_configurations,
    own_code=site_code,
    own_code_unread=site_code_unread,
    ci_programs=(
        ("mkdocs",),
        ("sphinx-build",),
        ("sphinx",),
        ("docusaurus",),
        ("mdbook",),
        ("hugo",),
        ("jekyll",),
        ("vitepress",),
        ("markdownlint",),
        ("markdownlint-cli2",),
        ("markdownlint-cli",),
        ("vale",),
        ("sphinx-lint",),
        ("lychee",),
        ("markdown-link-check",),
        ("mdbook-linkcheck",),
        ("linkinator",),
        ("muffet",),
        ("htmltest",),
        ("htmlproofer",),
        ("linkchecker",),
    ),
    ci_usage=re.compile(
        r"(?<![\w-])(?:actions-hugo|actions-mdbook|mkdocs-deploy-gh-pages|jekyll-build-pages|sphinx-notes/pages"
        r"|markdownlint-cli2-action|vale-action|lychee-action|github-action-markdown-link-check)\b"
    ),
)


# --- The build: the site's tests ------------------------------------------------------------------------------------


def _site(generator: str, how: str, runs: Callable[[Command, Facts], Run | None]) -> tuple[TestFiles, Tool]:
    """The generator's configuration as the site's test file, and its build as the test runner."""
    files = TestFiles(
        name=f"the {generator} site's configuration",
        languages=_only(generator),
        path=_CONFIGURATION[generator],
        written_in=_WRITTEN_IN[generator],
    )
    build = test_runner(
        name=f"{generator} build", languages=_only(generator), how=how, runs=runs, tests=tests_of(files.name)
    )
    return files, build


def _hugo_builds(command: Command, _facts: Facts) -> Run | None:
    """`hugo` alone or `hugo build` renders the site."""
    argv = resolved(command)
    if program(argv) != "hugo":
        return None
    subcommand = next((word for word in argv[1:] if not word.startswith("-")), None)
    return tested() if subcommand in (None, "build") else None


MKDOCS_SITE, MKDOCS_BUILD = _site(
    MKDOCS, "mkdocs build --strict", when(starts(("mkdocs", "build"), ("mkdocs", "gh-deploy")), tested)
)
SPHINX_SITE, SPHINX_BUILD = _site(
    SPHINX, "sphinx-build -W docs docs/_build", when(starts(("sphinx-build",), ("sphinx",)), tested)
)
DOCUSAURUS_SITE, DOCUSAURUS_BUILD = _site(
    DOCUSAURUS, "docusaurus build (npm run build)", when(starts(("docusaurus", "build")), tested)
)
MDBOOK_SITE, MDBOOK_BUILD = _site(
    MDBOOK, "mdbook build (and mdbook test)", when(starts(("mdbook", "build"), ("mdbook", "test")), tested)
)
HUGO_SITE, HUGO_BUILD = _site(HUGO, "hugo --minify", _hugo_builds)
JEKYLL_SITE, JEKYLL_BUILD = _site(
    JEKYLL, "jekyll build (bundle exec jekyll build)", when(starts(("jekyll", "build")), tested)
)

MKDOCS_DEPLOY_ACTION = Action(
    name="mhausenblas/mkdocs-deploy-gh-pages", runs=lambda _inputs: (("mkdocs", "gh-deploy", "--force"),)
)
VITEPRESS_SITE, VITEPRESS_BUILD = _site(VITEPRESS, "vitepress build docs", when(starts(("vitepress", "build")), tested))


def _vitepress_sites(context: Context) -> Iterator[Fact]:
    """VitePress configurations as test files, found here since hidden directories are not sources."""
    for path, generator in site_configurations(context.project):
        if generator == VITEPRESS:
            yield TestFile(origin=Origin(path=path), language=VITEPRESS, kind=VITEPRESS_SITE.name)


VITEPRESS_SITES = SettingsReader(name="VitePress sites", files=(), read_project=_vitepress_sites)
JEKYLL_PAGES_ACTION = Action(name="actions/jekyll-build-pages", runs=lambda _inputs: (("jekyll", "build"),))


def _sphinx_pages(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """`sphinx-notes/pages` runs sphinx-build with its `sphinx_build_options`."""
    return (("sphinx-build", *split_words(inputs.get("sphinx_build_options", ""))),)


SPHINX_PAGES_ACTION = Action(name="sphinx-notes/pages", runs=_sphinx_pages)


# --- Warnings as errors: the build fails on a warning ---------------------------------------------------------------

ON_BROKEN_LINKS = Requirement(
    name="onBrokenLinks: 'throw' in docusaurus.config", pattern=re.compile(r"onBrokenLinks:\s*['\"]throw['\"]")
)
DOCUSAURUS_SETTINGS = requirement_reader(
    "Docusaurus configuration",
    ("docusaurus.config.js", "docusaurus.config.ts", "docusaurus.config.mjs", "docusaurus.config.cjs"),
    (ON_BROKEN_LINKS,),
)


def _fails_on_warnings(generator: str, requirement: Requirement, hint: str, reads: tuple[str, ...] = ()) -> Practice:
    return Practice(
        name=PracticeName.WARNINGS_AS_ERRORS,
        languages=_only(generator),
        requirements=always(requirement),
        reads=reads,
        words=Wording(kind="warnings as errors", searched="CI configuration", hint=hint),
    )


MKDOCS_STRICT = _fails_on_warnings(
    MKDOCS,
    Requirement(name="mkdocs build --strict", runs=re.compile(r"\bmkdocs\b.*\s(?:--strict|-s)\b"), hints=("mkdocs",)),
    "build with mkdocs build --strict, which fails on a warning (a broken link, a page not in the nav)",
)
SPHINX_STRICT = _fails_on_warnings(
    SPHINX,
    Requirement(
        name="sphinx-build -W",
        runs=re.compile(r"\bsphinx(?:-build)?\b.*\s(?:-[a-zA-Z]*W[a-zA-Z]*|--fail-on-warning)\b"),
        hints=("sphinx",),
    ),
    "build with sphinx-build -W (--fail-on-warning), which fails on a warning",
)
DOCUSAURUS_STRICT = _fails_on_warnings(
    DOCUSAURUS,
    ON_BROKEN_LINKS,
    "set onBrokenLinks: 'throw' (and onBrokenMarkdownLinks) in docusaurus.config: a broken link fails the build",
    reads=(DOCUSAURUS_SETTINGS.name,),
)
HUGO_STRICT = _fails_on_warnings(
    HUGO,
    Requirement(name="hugo --panicOnWarning", runs=re.compile(r"\bhugo\b.*\s--panicOnWarning\b"), hints=("hugo",)),
    "build with hugo --panicOnWarning, which fails on a warning",
)
JEKYLL_STRICT = _fails_on_warnings(
    JEKYLL,
    Requirement(
        name="jekyll build --strict_front_matter",
        runs=re.compile(r"\bjekyll\b.*\s--strict_front_matter\b"),
        hints=("jekyll",),
    ),
    "build with jekyll build --strict_front_matter, which fails on a page whose front matter does not parse",
)


# --- Prose linters --------------------------------------------------------------------------------------------------

MARKDOWNLINT_SETTINGS = file_reader(
    "markdownlint",
    (
        ".markdownlint.yaml",
        ".markdownlint.yml",
        ".markdownlint.json",
        ".markdownlint.jsonc",
        ".markdownlint-cli2.yaml",
        ".markdownlint-cli2.jsonc",
        ".markdownlint-cli2.cjs",
        ".markdownlint-cli2.mjs",
    ),
)
MARKDOWNLINT = analyzer(
    name="markdownlint",
    languages=PROSE,
    how="markdownlint-cli2 (or DavidAnson/markdownlint-cli2-action)",
    # markdownlint-cli is the package name `npm exec` uses.
    analyses=when(starts(("markdownlint",), ("markdownlint-cli",), ("markdownlint-cli2",)), analysed),
    rules=defined_by(files=(MARKDOWNLINT_SETTINGS.name,)),
)
VALE_SETTINGS = file_reader("vale", (".vale.ini", "_vale.ini", "vale.ini"))
VALE = analyzer(
    name="vale",
    languages=PROSE,
    how="vale docs (or errata-ai/vale-action)",
    analyses=when(starts(("vale",)), analysed),
    rules=defined_by(files=(VALE_SETTINGS.name,), default=False),
)
# sphinx-lint, a reStructuredText linter with no configuration.
SPHINX_LINT = analyzer(
    name="sphinx-lint",
    languages=_only(SPHINX),
    how="sphinx-lint docs",
    analyses=when(starts(("sphinx-lint",)), analysed),
)
# codespell and aspell check spelling; recognised, not suggested.
CODESPELL = analyzer(
    name="codespell",
    languages=PROSE,
    how="",
    analyses=when(starts(("codespell",)), analysed),
)
ASPELL = analyzer(
    name="aspell",
    languages=PROSE,
    how="",
    analyses=when(starts(("aspell",)), analysed),
)
MARKDOWNLINT_ACTION = Action(
    name="DavidAnson/markdownlint-cli2-action",
    runs=lambda inputs: (("markdownlint-cli2", *split_words(inputs.get("globs", "**/*.md"))),),
)
VALE_ACTION = Action(name="errata-ai/vale-action", runs=lambda inputs: (("vale", inputs.get("files", ".")),))


# --- Link checking --------------------------------------------------------------------------------------------------


def _link_checker(name: str, how: str, *prefixes: tuple[str, ...]) -> Tool:
    """A link checker recognised by its program."""
    return link_checker(name=name, languages=PROSE, how=how, checks=when(starts(*prefixes), links_checked))


def _lychee(command: Command, _facts: Facts) -> Run | None:
    """lychee checks links; `--dump` only lists them."""
    argv = resolved(command)
    if program(argv) != "lychee" or has_option(argv, "--dump", "--dump-inputs"):
        return None
    return links_checked()


LYCHEE = link_checker(
    name="lychee",
    languages=PROSE,
    how="lychee --no-progress 'docs/**/*.md' (or lycheeverse/lychee-action)",
    checks=_lychee,
)
MARKDOWN_LINK_CHECK = _link_checker(
    "markdown-link-check",
    "markdown-link-check docs/*.md (or gaurav-nelson/github-action-markdown-link-check)",
    ("markdown-link-check",),
)
LINKINATOR = _link_checker("linkinator", "linkinator site --recurse", ("linkinator",))
MUFFET = _link_checker("muffet", "muffet http://localhost:8000 (the served site)", ("muffet",))
HTMLTEST = _link_checker("htmltest", "htmltest site", ("htmltest",))
HTMLPROOFER = _link_checker("HTMLProofer", "htmlproofer ./_site", ("htmlproofer",), ("html-proofer",))
LINKCHECKER = _link_checker("LinkChecker", "linkchecker site/index.html", ("linkchecker",))


def _sphinx_linkcheck(command: Command, _facts: Facts) -> Run | None:
    """Sphinx's `linkcheck` builder, or `make linkcheck` (taken at its word: the Make reader does not follow
    sphinx-quickstart's pattern rule)."""
    argv = resolved(command)
    if program(argv) in ("sphinx-build", "sphinx") and "linkcheck" in option_values(argv, "-b", "-M", "--builder"):
        return links_checked()
    return links_checked() if program(argv) == "make" and "linkcheck" in argv[1:] else None


SPHINX_LINKCHECK = link_checker(
    name="sphinx linkcheck",
    languages=_only(SPHINX),
    how="sphinx-build -b linkcheck docs docs/_build/linkcheck",
    checks=_sphinx_linkcheck,
)

# mdBook checks links with `[output.linkcheck]` in book.toml; MkDocs with the htmlproofer plugin in mkdocs.yml.
MDBOOK_SETTINGS = SettingsReader(
    name="mdbook",
    files=("book.toml",),
    read=lambda path, text: matched_settings(
        "mdbook", path, text, {"linkcheck": (re.compile(r"^\[output\.linkcheck\]", re.MULTILINE), True)}
    ),
)
MKDOCS_PLUGINS = SettingsReader(
    name="mkdocs plugins",
    files=("mkdocs.yml", "mkdocs.yaml"),
    read=lambda path, text: matched_settings(
        "mkdocs",
        path,
        text,
        {"htmlproofer plugin": (re.compile(r"^\s*-\s*htmlproofer\b|^\s*htmlproofer:", re.M), True)},
    ),
)


def _with_setting(build: Callable[[Command], bool], tool: str, key: str) -> Callable[[Command, Facts], Run | None]:
    """A build that checks links when the configuration turns the checker on."""

    def claims(command: Command, facts: Facts) -> Run | None:
        if not build(command):
            return None
        read = facts.where(Setting, tool=tool, key=key)
        return links_checked(read=read) if read else None

    return claims


def _mdbook_linkcheck(command: Command, facts: Facts) -> Run | None:
    if starts(("mdbook-linkcheck",))(command):
        return links_checked()
    return _with_setting(starts(("mdbook", "build"), ("mdbook", "test")), "mdbook", "linkcheck")(command, facts)


MDBOOK_LINKCHECK = link_checker(
    name="mdbook-linkcheck",
    languages=_only(MDBOOK),
    how="mdbook build with [output.linkcheck] in book.toml (mdbook-linkcheck installed)",
    checks=_mdbook_linkcheck,
    reads=(MDBOOK_SETTINGS.name,),
)
MKDOCS_HTMLPROOFER = link_checker(
    name="mkdocs-htmlproofer-plugin",
    languages=_only(MKDOCS),
    how="mkdocs build with htmlproofer in mkdocs.yml's plugins",
    checks=_with_setting(starts(("mkdocs", "build"), ("mkdocs", "gh-deploy")), "mkdocs", "htmlproofer plugin"),
    reads=(MKDOCS_PLUGINS.name,),
)


def _lychee_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """lychee-action runs lychee with its `args`; with `fail: false` it only reports."""
    if inputs.get("fail", "true").strip().lower() == "false":
        return ()
    args = inputs.get("args", "--verbose --no-progress './**/*.md' './**/*.html' './**/*.rst'")
    return (("lychee", *split_words(args)),)


def _markdown_link_check_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    return (("markdown-link-check", inputs.get("folder-path", ".")),)


LYCHEE_ACTION = Action(name="lycheeverse/lychee-action", runs=_lychee_action)
MARKDOWN_LINK_CHECK_ACTION = Action(
    name="gaurav-nelson/github-action-markdown-link-check", runs=_markdown_link_check_action
)
MARKDOWN_LINK_CHECK_ACTION_FORK = Action(
    name="tcort/github-action-markdown-link-check", runs=_markdown_link_check_action
)


# --- The built site ---------------------------------------------------------------------------------------------------


def _built_site(generator: str, *names: str) -> tuple[BuildOutput, ...]:
    return tuple(
        BuildOutput(
            languages=_only(generator),
            name=f"the {generator} site {name}/",
            globs=ignored_at_top_level(re.escape(name)),
            paths=directories(name),
            hint=f"consider ignoring {name}/",
            artifacts=(f"{name}/",),
        )
        for name in names
    )


MKDOCS_OUTPUT = _built_site(MKDOCS, "site")
# sphinx-quickstart's `--sep` layout builds into build/html/.
SPHINX_OUTPUT = tuple(replace(output, separate_build=("build/html/",)) for output in _built_site(SPHINX, "_build"))
DOCUSAURUS_OUTPUT = _built_site(DOCUSAURUS, "build", ".docusaurus")
MDBOOK_OUTPUT = _built_site(MDBOOK, "book")
HUGO_OUTPUT = _built_site(HUGO, "public")
JEKYLL_OUTPUT = _built_site(JEKYLL, "_site", ".jekyll-cache")
VITEPRESS_OUTPUT = _built_site(VITEPRESS, ".vitepress/dist", ".vitepress/cache")
