// The HTML report's scripts (emptyproof/views/assets: report.js and theme.js) in jsdom, on a report the Python
// package of this checkout writes.
import assert from "node:assert/strict";
import { before, test } from "node:test";
import { page, report, run } from "./load.mjs";

let html = "";
before(() => {
  html = report();
});

/** Facts to browse: `count` of them, of two kinds, every third with a link, and fields of each sort. */
function facts(count) {
  const listed = Array.from({ length: count }, (_, n) => ({
    k: n % 2 ? "SourceFile" : "BuildFile",
    o: `src/f${n}.py`,
    u: n % 3 ? null : `https://example.com/f${n}`,
    f: { language: "Python", lines: n, tags: n % 4 ? ["a"] : [], empty: "", none: null, off: false, on: true },
  }));
  const kinds = [
    ["BuildFile", Math.ceil(count / 2), "A build file."],
    ["SourceFile", Math.floor(count / 2), ""],
  ];
  return JSON.stringify({ facts: listed, kinds });
}

/** The report at `hash`, its facts `data` if given, its scripts run (theme.js first, as the report runs them). */
function opened({ hash = "", data = null, storage = null, search = "", framed = false } = {}) {
  const dom = page(html, `https://example.com/report.html${search}${hash}`);
  const { window } = dom;
  if (framed) Object.defineProperty(window, "parent", { value: {}, configurable: true });
  if (data) window.document.getElementById("facts-data").textContent = data;
  if (storage) Object.defineProperty(window, "localStorage", { value: storage, configurable: true });
  window.matchMedia = (query) => ({ matches: query === "(prefers-color-scheme: dark)" && window.prefersDark === true });
  run(dom.getInternalVMContext(), "emptyproof/views/assets/theme.js");
  run(dom.getInternalVMContext(), "emptyproof/views/assets/report.js");
  const document = window.document;
  return {
    window,
    document,
    $: (selector) => document.querySelector(selector),
    $$: (selector) => [...document.querySelectorAll(selector)],
  };
}

const shown = (node) => node.style.display !== "none";
const click = (node) => node.dispatchEvent(new node.ownerDocument.defaultView.MouseEvent("click", { bubbles: true }));

test("the results filter by status", () => {
  const { $, $$ } = opened();
  const skipped = $$('details.check[data-status="SKIP"]');
  const failed = $$('details.check[data-status="FAIL"]');
  assert.ok(skipped.length && failed.length);
  assert.ok(skipped.every((node) => !shown(node))); // SKIP starts hidden
  assert.ok(failed.every(shown));
  const button = $('.filter[data-filter="FAIL"]');
  click(button);
  assert.equal(button.getAttribute("aria-pressed"), "false");
  assert.ok(failed.every((node) => !shown(node)));
  click(button);
  assert.ok(failed.every(shown));
});

test("the results filter by text, and a category with none shown is hidden", () => {
  const { window, $, $$ } = opened();
  const search = $("#result-search");
  search.value = "FUZZ-TESTING";
  search.dispatchEvent(new window.Event("input"));
  const visible = $$("details.check").filter(shown);
  assert.deepEqual(
    visible.map((node) => node.id),
    ["check-fuzz-testing"],
  );
  const categories = $$(".category");
  assert.equal(categories.filter(shown).length, 1);
  assert.ok(categories.filter(shown)[0].contains(visible[0]));
  assert.equal(categories.filter(shown)[0].style.display, "");
  search.value = "";
  search.dispatchEvent(new window.Event("input"));
  // The categories the search hid, that hold a result shown again, are shown again.
  const again = categories.filter(
    (category) => !category.contains(visible[0]) && [...category.querySelectorAll("details.check")].some(shown),
  );
  assert.ok(again.length);
  assert.deepEqual(
    again.map((category) => category.style.display),
    again.map(() => ""),
  );
});

test("a link to a result opens it, shown even where a filter hides it", () => {
  const { window, $ } = opened({ hash: "#check-license" });
  assert.equal($("#check-license").open, true);
  const skipped = $('details.check[data-status="SKIP"]');
  window.location.hash = "#" + skipped.id;
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  assert.equal(skipped.open, true);
  assert.equal(skipped.style.display, "");
  window.location.hash = "#results"; // a section, not a result
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  assert.equal($("#results").open, undefined);
});

test("a link to a place opens its result and brings the place into view", () => {
  const { window, $, $$ } = opened();
  const row = $$("details.check tr[id]").find((node) => !node.closest("details.check").open);
  assert.ok(row && row.id.startsWith(row.closest("details.check").id + "--"));
  const scrolled = [];
  window.HTMLElement.prototype.scrollIntoView = function () {
    scrolled.push(this.id);
  };
  window.location.hash = "#" + row.id;
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  assert.equal(row.closest("details.check").open, true);
  assert.deepEqual(scrolled, [row.id]);
  window.location.hash = "#check-license"; // the result itself: the browser scrolls to it
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  assert.equal($("#check-license").open, true);
  assert.deepEqual(scrolled, [row.id]);
  window.location.hash = "#nothing-here"; // an id the report does not hold
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  assert.deepEqual(scrolled, [row.id]);
});

test("the navigation follows the section on screen", () => {
  const { window, document, $$ } = opened();
  const links = $$(".topbar nav a");
  assert.ok(links.at(-1).classList.contains("active")); // jsdom lays nothing out: every section is at the top
  // On screen: a section whose top is above 120 pixels; the last of those is the one read.
  const tops = Object.fromEntries(links.map((link, n) => [link.getAttribute("href"), n < 2 ? 119 : 120]));
  for (const link of links) {
    const section = document.querySelector(link.getAttribute("href"));
    if (section) section.getBoundingClientRect = () => ({ top: tops[link.getAttribute("href")] });
  }
  document.dispatchEvent(new window.Event("scroll"));
  assert.deepEqual(
    links.map((link) => link.classList.contains("active")),
    links.map((_, n) => n === 1),
  );
  // A screen reader hears it too: the section on screen is the current one, and only it.
  assert.deepEqual(
    links.map((link) => link.getAttribute("aria-current")),
    links.map((_, n) => (n === 1 ? "true" : null)),
  );
});

test("the facts' kinds are buttons, with their count and what each is", () => {
  const { $$ } = opened({ data: facts(120) });
  const kinds = $$("#fact-kinds button");
  assert.deepEqual(
    kinds.map((button) => button.textContent),
    ["All facts120", "BuildFile60", "SourceFile60"],
  );
  assert.equal(kinds[1].title, "A build file.");
  assert.equal(kinds[2].hasAttribute("title"), false);
  assert.equal(kinds[0].hasAttribute("title"), false);
  assert.deepEqual(
    kinds.map((button) => button.className),
    ["active", "", ""],
  );
  assert.deepEqual(
    [...kinds[1].children].map((span) => [span.getAttribute("class"), span.textContent]),
    [
      [null, "BuildFile"],
      ["n", "60"],
    ],
  );
});

test("the facts are shown a page at a time", () => {
  const { $ } = opened({ data: facts(120) });
  assert.equal($("#fact-doc").textContent, "Every fact, in the order the stages found them.");
  assert.equal($("#fact-page").textContent, "1 to 50 of 120");
  assert.equal($("#fact-list").children.length, 50);
  assert.equal($("#fact-list").childNodes.length, 50); // the facts alone
  assert.equal($("#fact-prev").disabled, true);
  assert.equal($("#fact-next").disabled, false);
  click($("#fact-next"));
  click($("#fact-next"));
  assert.equal($("#fact-page").textContent, "101 to 120 of 120");
  assert.equal($("#fact-next").disabled, true);
  click($("#fact-prev"));
  assert.equal($("#fact-page").textContent, "51 to 100 of 120");
  assert.equal($("#fact-prev").disabled, false);
});

test("the facts are browsed by kind, and searched", () => {
  const { window, $, $$ } = opened({ data: facts(120) });
  const kinds = $$("#fact-kinds button");
  click($("#fact-next"));
  click(kinds[2]);
  assert.ok(kinds[2].classList.contains("active") && !kinds[0].classList.contains("active"));
  assert.equal($("#fact-doc").textContent, "");
  assert.equal($("#fact-page").textContent, "1 to 50 of 60"); // from the first page again
  click(kinds[1]);
  assert.equal($("#fact-doc").textContent, "A build file.");
  const search = $("#fact-search");
  search.value = "F99.PY";
  search.dispatchEvent(new window.Event("input"));
  assert.equal($("#fact-page").textContent, "No fact matches.");
  click(kinds[0]);
  assert.equal($("#fact-page").textContent, "1 to 1 of 1");
  for (const text of ["buildfile src/f2.py", 'src/f2.py {"language"']) {
    search.value = text; // the kind, the origin and the fields, as one text
    search.dispatchEvent(new window.Event("input"));
    assert.equal($("#fact-page").textContent, "1 to 1 of 1");
  }
});

test("a fact shows its kind, its origin (a link where it has one) and the fields that say something", () => {
  const { $$ } = opened({ data: facts(4) });
  const [linked, plain] = $$("#fact-list .fact");
  assert.equal(linked.querySelector("strong").textContent, "BuildFile");
  assert.equal(linked.firstChild.textContent, "BuildFile src/f0.py");
  const unclassed = [...linked.querySelectorAll("strong, dl, dt, dd"), linked.firstChild];
  assert.ok(unclassed.every((node) => !node.hasAttribute("class")));
  const origin = linked.querySelector("a.origin");
  assert.equal(origin.href, "https://example.com/f0");
  assert.equal(origin.target, "_blank");
  assert.equal(origin.rel, "noopener");
  assert.equal(plain.querySelector("span.origin.muted").textContent, "src/f1.py");
  const fields = (fact) => [...fact.querySelectorAll("dt")].map((dt) => [dt.textContent, dt.nextSibling.textContent]);
  assert.deepEqual(fields(linked), [
    ["language", "Python"],
    ["lines", "0"],
    ["on", "true"],
  ]);
  assert.deepEqual(fields(plain), [
    ["language", "Python"],
    ["lines", "1"],
    ["tags", '["a"]'],
    ["on", "true"],
  ]);
});

test("trees open and close with the arrow keys", () => {
  const { window, document } = opened({ data: facts(1) });
  document.body.insertAdjacentHTML(
    "beforeend",
    '<details id="outer" open><summary id="o">o</summary><div><details id="inner"><summary id="i">i</summary></details></div></details>',
  );
  const key = (id, name) => {
    const event = new window.KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true });
    document.getElementById(id).dispatchEvent(event);
    return event.defaultPrevented;
  };
  const inner = document.getElementById("inner");
  assert.equal(key("i", "ArrowRight"), true);
  assert.equal(inner.open, true);
  assert.equal(key("i", "ArrowRight"), false); // already open
  assert.equal(key("i", "ArrowLeft"), true);
  assert.equal(inner.open, false);
  key("i", "ArrowLeft"); // closed: on to the summary around it
  assert.equal(document.activeElement.id, "o");
  key("o", "ArrowLeft");
  assert.equal(document.getElementById("outer").open, false);
  assert.equal(key("o", "ArrowLeft"), true); // closed, and nothing around it
  assert.equal(key("outer", "ArrowRight"), false); // not a summary
  assert.equal(key("o", "Enter"), false);
});

/** A localStorage that keeps `saved` and the theme set, or one that refuses to be used. */
function storage(saved, refuses = false) {
  const kept = new Map([["pv-theme", saved]]);
  const refused = () => {
    if (refuses) throw new Error("denied");
  };
  return {
    kept,
    getItem: (key) => (refused(), kept.get(key) ?? null),
    setItem: (key, value) => (refused(), kept.set(key, value)),
  };
}

test("the theme kept is the one shown, and the button switches it and keeps it", () => {
  const kept = storage("dark");
  const { document, $ } = opened({ storage: kept });
  assert.equal(document.documentElement.dataset.theme, "dark");
  click($(".theme-toggle"));
  assert.equal(document.documentElement.dataset.theme, "light");
  assert.equal(kept.kept.get("pv-theme"), "light");
  click($(".theme-toggle"));
  assert.equal(document.documentElement.dataset.theme, "dark");
});

test("with no theme kept, the button switches from the system's", () => {
  for (const dark of [true, false]) {
    const { window, document, $ } = opened({ storage: storage(null) });
    window.prefersDark = dark;
    assert.equal(document.documentElement.dataset.theme, undefined);
    click($(".theme-toggle"));
    assert.equal(document.documentElement.dataset.theme, dark ? "light" : "dark");
  }
});

test("a storage that refuses is no matter, and a click elsewhere changes nothing", () => {
  const { document, $ } = opened({ storage: storage(null, true) });
  click($(".theme-toggle"));
  assert.equal(document.documentElement.dataset.theme, "dark");
  click(document.body);
  assert.equal(document.documentElement.dataset.theme, "dark");
  document.dispatchEvent(new document.defaultView.MouseEvent("click")); // a target with no closest()
  assert.equal(document.documentElement.dataset.theme, "dark");
});

/** Each element brought into view, by id, once the scrolling is watched. */
function watchScrolling(window) {
  const scrolled = [];
  window.HTMLElement.prototype.scrollIntoView = function () {
    scrolled.push(this.id);
  };
  return scrolled;
}

test("a link to a result hidden with its whole category shows them both", () => {
  const { window, $, $$ } = opened();
  const search = $("#result-search");
  search.value = "no result says this";
  search.dispatchEvent(new window.Event("input"));
  assert.ok($$(".category").every((node) => !shown(node)));
  window.location.hash = "#check-coverage";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  assert.ok(shown($("#check-coverage")));
  assert.ok(shown($("#check-coverage").closest(".category")));
});

test("a place with no row of its own opens its check", () => {
  const { window, $ } = opened();
  const scrolled = watchScrolling(window);
  window.location.hash = "#check-license--nowhere";
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  assert.equal($("#check-license").open, true);
  assert.deepEqual(scrolled, ["check-license"]);
});

test("a link inside the report is followed by its fragment, and followed again reopens what was closed", () => {
  const { window, document, $ } = opened();
  const scrolled = watchScrolling(window);
  const link = document.createElement("a");
  link.setAttribute("href", "#check-license");
  document.body.appendChild(link);
  const event = new window.MouseEvent("click", { bubbles: true, cancelable: true });
  link.dispatchEvent(event);
  assert.equal(event.defaultPrevented, true);
  assert.equal(window.location.hash, "#check-license");
  window.dispatchEvent(new window.HashChangeEvent("hashchange"));
  assert.equal($("#check-license").open, true);
  $("#check-license").open = false;
  click(link);
  assert.equal($("#check-license").open, true);
  assert.deepEqual(scrolled, ["check-license"]);
});

test("a section linked again is brought into view again; a click with a modifier is the browser's", () => {
  const { window, document } = opened({ hash: "#results" });
  const scrolled = watchScrolling(window);
  click(document.querySelector('.topbar nav a[href="#results"]'));
  assert.deepEqual(scrolled, ["results"]);
  const modified = new window.MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: true });
  document.querySelector('.topbar nav a[href="#facts"]').dispatchEvent(modified);
  assert.equal(modified.defaultPrevented, false);
  assert.equal(window.location.hash, "#results");
  click(document.body); // not on a link
  assert.equal(window.location.hash, "#results");
});

test("in a frame, a link out of the report opens in a tab of its own", () => {
  const outside = (document) =>
    [...document.querySelectorAll("a[href]")].filter((a) => !a.getAttribute("href").startsWith("#"));
  const framed = opened({ framed: true }).document;
  assert.ok(outside(framed).length);
  assert.ok(outside(framed).every((a) => a.target === "_blank" && a.rel === "noopener"));
  assert.ok(outside(opened().document).every((a) => a.target === ""));
});

test("the filters and the search are kept in the address, and read back from it", () => {
  const { window, $, $$ } = opened({ search: "?status=FAIL&q=coverage" });
  const search = $("#result-search");
  assert.equal(search.value, "coverage");
  assert.equal($('.filter[data-filter="FAIL"]').getAttribute("aria-pressed"), "true");
  assert.equal($('.filter[data-filter="SKIP"]').getAttribute("aria-pressed"), "false");
  assert.ok(
    $$("details.check")
      .filter(shown)
      .every((node) => node.dataset.status === "FAIL"),
  );
  search.value = "";
  search.dispatchEvent(new window.Event("input"));
  assert.equal(window.location.search, "?status=FAIL");
  const first = opened();
  click(first.$('.filter[data-filter="FAIL"]'));
  assert.ok(first.window.location.search.startsWith("?status="));
  click(first.$('.filter[data-filter="FAIL"]'));
  assert.equal(first.window.location.search, "");
  assert.equal(first.window.location.pathname, "/report.html");
});

test("an address that cannot change leaves the filters working", () => {
  const { window, $, $$ } = opened();
  window.history.replaceState = () => {
    throw new window.DOMException("refused", "SecurityError");
  };
  click($('.filter[data-filter="FAIL"]'));
  assert.ok($$('details.check[data-status="FAIL"]').every((node) => !shown(node)));
});

test("in a frame, the theme the page around it passes is the one shown", () => {
  const { window, document } = opened();
  const cases = [
    [{ theme: "dark" }, window.parent, "dark"],
    [{ theme: "light" }, window.parent, "light"],
    [{ theme: "blue" }, window.parent, "light"],
    [{ theme: "dark" }, null, "light"],
    [null, window.parent, "light"],
  ];
  for (const [data, source, expected] of cases) {
    window.dispatchEvent(new window.MessageEvent("message", { data, source }));
    assert.equal(document.documentElement.dataset.theme, expected);
  }
});
