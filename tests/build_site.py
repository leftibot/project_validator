"""Build the documentation site CI publishes to GitHub Pages: README, docs/, the support matrix and the browser page.

    python tests/build_site.py OUTPUT [--repository OWNER/NAME] [--ref BRANCH] [--revision SHA] [--project-reports DATA]

The site mirrors the repository: README.md becomes index.html, docs/<page>.md becomes docs/<page>.html, and
docs/ecosystems/ gets an index page. Each page says which commit it was built from. Links to other pages point at
those pages; links to other repository files point at GitHub at the built revision. The project reports are built from
the nightly results in DATA (the `project-reports-data` branch), or just list the projects before the first night.
"""

from __future__ import annotations

import argparse
import html
import posixpath
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import markdown

from project_reports import entries
from project_reports.site import build as build_project_reports
from project_validator import checks_page
from project_validator.addresses import SITE
from project_validator.plugins import discover
from project_validator.support_matrix import render, support_matrix
from project_validator.views.theme import STYLESHEET, THEME_SCRIPT, asset

ROOT = Path(__file__).resolve().parent.parent
# toc gives headings GitHub's ids, for `#anchor` links; attr_list gives the Checks page its `check-…` ids.
EXTENSIONS = ("tables", "fenced_code", "toc", "attr_list")
NAVIGATION = (
    ("index.html", "Overview"),
    ("docs/usage.html", "Usage"),
    ("docs/checks.html", "Checks"),
    ("docs/score.html", "Score"),
    ("docs/ecosystems/index.html", "Ecosystems"),
    ("docs/support-matrix.html", "Support matrix"),
    ("project-reports/index.html", "Project reports"),
    ("app/index.html", "In your browser"),
    ("docs/architecture.html", "Architecture"),
)
# A page with this many sections or more opens with a table of its contents (upstream #551 D3).
TOC_FROM = 4
_LINK = re.compile(r"\]\((?P<target>[^)\s]+)(?P<title>\s+\"[^\"]*\")?\)")
_HEADING = re.compile(r"^# (?P<title>.+)$", re.MULTILINE)
# The HTML report's design, plus the site's own additions.
STYLE = STYLESHEET + "\n" + asset("site.css")
TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} - project_validator</title>
<link rel="stylesheet" href="{to_root}style.css">
<script>{theme}</script>
</head>
<body>
<header class="topbar"><div class="wrap">
<a class="brand" href="{to_root}index.html"><span class="logo">pv</span>project_validator</a>
<nav aria-label="Site">{navigation}</nav>
<button class="theme-toggle" type="button" aria-label="Theme: switch between light and dark">Theme</button>
</div></header>
<main class="page wrap{wide}"><div class="prose{kind}">
{body}
</div></main>
<footer>Built from <code>{ref}</code> at <a href="{commit_url}">{short}</a> on {date}.</footer>
<script src="{to_root}site.js"></script>
</body>
</html>
"""
# Pages laid out at full width, for their wide tables.
WIDE = ("docs/support-matrix.html", "project-reports/")


@dataclass(frozen=True, slots=True, kw_only=True)
class Site:
    """The GitHub repository, branch and commit the site is built from."""

    repository: str
    ref: str
    revision: str

    @property
    def commit_url(self) -> str:
        return f"https://github.com/{self.repository}/commit/{self.revision}"

    @property
    def pages_url(self) -> str:
        """Where GitHub Pages publishes the site."""
        owner, _, name = self.repository.partition("/")
        return f"https://{owner.lower()}.github.io/{name}/"

    def file_url(self, path: str, directory: bool) -> str:
        kind = "tree" if directory else "blob"
        return f"https://github.com/{self.repository}/{kind}/{self.revision}/{path}"


def title_of(source: str) -> str:
    """The page's first heading, without its code marks."""
    found = _HEADING.search(source)
    return found.group("title").replace("`", "") if found else "project_validator"


def _html_path(markdown_path: str) -> str:
    return "index.html" if markdown_path == "README.md" else markdown_path.removesuffix(".md") + ".html"


def _ecosystems_index(ecosystem_pages: dict[str, str]) -> str:
    """A page listing the ecosystem pages by their titles."""
    entries = sorted((title_of(source), posixpath.basename(path)) for path, source in ecosystem_pages.items())
    lines = [f"- [{title}]({name})" for title, name in entries]
    return "# Ecosystems\n\nThe ecosystems the validator recognises, and what each check accepts for each.\n\n" + (
        "\n".join(lines) + "\n"
    )


def pages(root: Path) -> dict[str, str]:
    """The site's pages: Markdown source by site path (`index.html`, `docs/<page>.html`, …)."""
    sources = {path: (root / path).read_text(encoding="utf-8") for path in ("README.md", "project_reports/README.md")}
    for path in sorted((root / "docs").rglob("*.md")):
        sources[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    ecosystems = {path: source for path, source in sources.items() if path.startswith("docs/ecosystems/")}
    sources["docs/ecosystems/index.md"] = _ecosystems_index(ecosystems)
    checks = discover().checks
    sources["docs/checks.md"] = checks_page.render(sources["docs/checks.md"], checks)
    sources["docs/support-matrix.md"] = render(support_matrix(checks))
    return {_html_path(path): source for path, source in sources.items()}


def rewrite_links(source: str, page: str, site_pages: set[str], site: Site, root: Path) -> str:
    """Point the page's relative links at the site's pages, or at GitHub for the rest of the repository."""
    directory = posixpath.dirname(page)

    def replace(found: re.Match[str]) -> str:
        target = found.group("target")
        if "://" in target or target.startswith(("#", "mailto:")):
            return found.group(0)
        path, _, fragment = target.partition("#")
        resolved = posixpath.normpath(posixpath.join(directory, path))
        anchor = f"#{fragment}" if fragment else ""
        for candidate in (_html_path(resolved), posixpath.join(resolved, "index.html")):
            if candidate in site_pages:
                return f"]({posixpath.relpath(candidate, directory or '.')}{anchor}{found.group('title') or ''})"
        url = site.file_url(resolved, directory=(root / resolved).is_dir())
        return f"]({url}{anchor}{found.group('title') or ''})"

    return _LINK.sub(replace, source)


def render_page(source: str, page: str, site: Site, date: str) -> str:
    """The page as a complete HTML document, with the site's navigation and where it was built from."""
    directory = posixpath.dirname(page)
    to_root = "../" * directory.count("/") + ("../" if directory else "")
    navigation = "".join(
        f'<a href="{to_root}{target}"{_active(target, page)}>{label}</a>' for target, label in NAVIGATION
    )
    # Code blocks and tables may scroll sideways, so they take focus for keyboard scrolling.
    body = _html(source).replace("<pre>", '<pre tabindex="0">')
    body = body.replace("<table>", '<table tabindex="0">')
    body = _relative(body, to_root, site)
    support = page == "docs/support-matrix.html"
    return TEMPLATE.format(
        title=html.escape(title_of(source)),
        to_root=to_root,
        theme=THEME_SCRIPT,
        navigation=navigation,
        wide=" wide" if page.startswith(WIDE) else "",
        kind=" support" if support else "",
        ref=html.escape(site.ref),
        commit_url=site.commit_url,
        short=site.revision[:7],
        date=date,
        body=_mark_support_cells(body) if support else body,
    )


def _html(source: str) -> str:
    """The page's Markdown as HTML: self-linked headings, and a table of contents on long pages (upstream #551 D3)."""
    converter = markdown.Markdown(
        extensions=list(EXTENSIONS),
        extension_configs={"toc": {"permalink": "#", "permalink_title": "Link to this section", "toc_depth": "2-3"}},
    )
    body = converter.convert(source)
    if source.count("\n## ") < TOC_FROM:
        return body
    toc = vars(converter)["toc"]  # what the toc extension sets on the converter
    contents = f'<nav class="contents" aria-label="On this page"><strong>On this page</strong>{toc}</nav>'
    title_end = body.find("</h1>")
    return body[: title_end + 5] + contents + body[title_end + 5 :] if title_end >= 0 else contents + body


def _relative(body: str, to_root: str, site: Site) -> str:
    """Make links to the published site relative, so they stay on the site being read (a preview or a fork's).

    A folder link becomes its index page.
    """

    def relative(found: re.Match[str]) -> str:
        path = found.group("path")
        return f'href="{to_root}{path + "index.html" if not path or path.endswith("/") else path}'

    for published in dict.fromkeys((SITE, site.pages_url)):
        body = re.sub(f'href="{re.escape(published)}(?P<path>[^"#]*)', relative, body)
    return body


def _active(target: str, page: str) -> str:
    """The navigation link of `page`, or of the section it is in (`project-reports/` for a project's page), marked."""
    section = target.removesuffix("index.html") if "/" in target and target.endswith("/index.html") else target
    return ' class="active" aria-current="page"' if target == page or page.startswith(section) else ""


_CELL = re.compile(r"<td>(?P<text>[^<]*)</td>")


def _mark_support_cells(body: str) -> str:
    """The support matrix's cells, marked as applying (tools, a tick or an arrow) or not (a dash)."""

    def mark(found: re.Match[str]) -> str:
        text = found.group("text").strip()
        kind = "none" if text in ("—", "") else "applies"
        return f'<td class="{kind}">{found.group("text")}</td>'

    return _CELL.sub(mark, body)


def build(root: Path, output: Path, site: Site, reports: Path | None = None) -> list[str]:
    """Write the site to `output`, the project reports from `reports`; return the paths written."""
    date = datetime.now(UTC).date().isoformat()
    sources = pages(root)
    report_pages, report_files = build_project_reports(
        entries(root / "project_reports" / "projects.toml"), reports, site.pages_url
    )
    sources |= report_pages
    written = []
    for page, source in sources.items():
        linked = rewrite_links(source, page, set(sources), site, root)
        target = output / page
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_page(linked, page, site, date), encoding="utf-8")
        written.append(page)
    for path, text in report_files.items():
        target = output / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(path)
    (output / "style.css").write_text(STYLE, encoding="utf-8")
    (output / "site.js").write_text(asset("site.js"), encoding="utf-8")
    return [*written, *_browser_page(root, output), "style.css", "site.js"]


def _browser_page(root: Path, output: Path) -> list[str]:
    """Write the browser page (app/) from web/ with the shared design; return the paths written.

    The pages workflow adds the wheel it installs.
    """
    files = {path.name: path.read_text(encoding="utf-8") for path in sorted((root / "web").iterdir())}
    files |= {"theme.css": STYLESHEET, "theme.js": THEME_SCRIPT}
    (output / "app").mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (output / "app" / name).write_text(text, encoding="utf-8")
    return [f"app/{name}" for name in files]


def _git(*arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - argv list, no shell
        ["git", "-C", str(ROOT), *arguments],  # noqa: S607 - git from PATH, as the suite does
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Build the documentation site.")
    parser.add_argument("output", type=Path, help="the directory to write the site to")
    parser.add_argument("--repository", default="found-empty/emptyproof", help="the GitHub repository")
    parser.add_argument("--ref", default=None, help="the branch the pages reflect (default: the current one)")
    parser.add_argument("--revision", default=None, help="the commit the pages reflect (default: HEAD)")
    parser.add_argument("--project-reports", type=Path, default=None, help="the project reports' nightly results")
    arguments = parser.parse_args(argv[1:])
    site = Site(
        repository=arguments.repository,
        ref=arguments.ref or _git("branch", "--show-current") or "HEAD",
        revision=arguments.revision or _git("rev-parse", "HEAD"),
    )
    for page in build(ROOT, arguments.output, site, arguments.project_reports):
        print(page)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
