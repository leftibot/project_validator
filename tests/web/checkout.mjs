// What the tests read of this checkout: its root, and the HTML report its Python package writes.
import { spawnSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

/** The validator's HTML report on a fixture (or on the project at an absolute path), written by the Python package of
 * this checkout ($PYTHON, else python3). */
export function report(fixture = "bare_python") {
  const python = process.env.PYTHON || "python3";
  const project = path.isAbsolute(fixture) ? fixture : `tests/fixtures/${fixture}`;
  const args = ["-m", "emptyproof", "--format", "html", project];
  const done = spawnSync(python, args, { cwd: ROOT, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 });
  if (!done.stdout.startsWith("<!DOCTYPE html>")) throw new Error(`no report from ${python}: ${done.stderr}`);
  return done.stdout;
}

// Three listed projects' results, recorded as a night's, for the site's project reports (tests/build_site.py).
const NIGHT = `
import sys
from pathlib import Path
from project_reports import entries
from project_reports.evaluation import write
from project_reports.history import record
from tests.test_project_reports import _result
out = Path(sys.argv[1])
for number, entry in enumerate(entries()[:3]):
    write(_result(entry.name, 40 + 25 * number, language=entry.language, lines=5_000 * 10**number), out / "results")
record(out / "results", out / "data", "2026-11-18")
`;

/** The documentation site with its project reports, built by this checkout into test-results/ (where the server
 * reaches it); the directory it is in, relative to the root. */
export function site() {
  const python = process.env.PYTHON || "python3";
  const out = path.join("test-results", "site-build");
  const run = (...args) => {
    const env = { ...process.env, PYTHONPATH: ROOT }; // as the pages workflow runs tests/build_site.py
    const done = spawnSync(python, args, { cwd: ROOT, encoding: "utf8", env });
    if (done.status !== 0) throw new Error(`${args.join(" ")} failed: ${done.stderr}`);
  };
  run("-c", NIGHT, out);
  run("tests/build_site.py", path.join(out, "site"), "--project-reports", path.join(out, "data"));
  return path.join(out, "site");
}

/** A project of `units` Python packages, one per folder, whose report has a matrix wider than any screen; the directory
 * it is in. */
export function wideProject(units = 40) {
  const root = path.join(ROOT, "test-results", "wide-project");
  for (let unit = 0; unit < units; unit += 1) {
    mkdirSync(path.join(root, `package-${unit}`, "src"), { recursive: true });
    writeFileSync(path.join(root, `package-${unit}`, "pyproject.toml"), `[project]\nname = "package-${unit}"\n`);
    writeFileSync(path.join(root, `package-${unit}`, "src", "main.py"), "print(1)\n");
  }
  return root;
}
