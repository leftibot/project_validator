// The documentation site's script (emptyproof/views/assets/site.js) in jsdom, on an index of project reports laid
// out as project_reports/site.py writes it: the tabs filter, the columns sort, and the address keeps both.
import assert from "node:assert/strict";
import { test } from "node:test";
import { page, run } from "./load.mjs";

const INDEX = `<!DOCTYPE html><html><body>
<div class="tabs" role="group">
  <button class="tab" data-filter="language" data-value="" aria-pressed="true">All languages</button>
  <button class="tab" data-filter="language" data-value="Rust" aria-pressed="false">Rust</button>
  <button class="tab" data-filter="language" data-value="C++" aria-pressed="false">C++</button>
  <button class="tab" data-filter="kind" data-value="" aria-pressed="true">All kinds</button>
  <button class="tab" data-filter="kind" data-value="tool" aria-pressed="false">tool</button>
</div>
<table class="reports"><thead><tr>
  <th data-type="text" aria-sort="ascending"><button>Project</button></th>
  <th data-type="number"><button>Score</button></th>
</tr></thead><tbody>
  <tr data-language="Rust" data-kind="tool"><td>b/one</td><td data-sort="40">40%</td></tr>
  <tr data-language="C++" data-kind="library"><td>a/two</td><td data-sort="90">90%</td></tr>
  <tr data-language="Rust" data-kind="library"><td>c/three</td><td data-sort="10">10%</td></tr>
</tbody></table></body></html>`;

/** The index at `search`, the site's script run; its rows' names in order, and those shown. */
function opened(search = "", html = INDEX) {
  const dom = page(html, `https://example.com/project-reports/index.html${search}`);
  run(dom.getInternalVMContext(), "emptyproof/views/assets/site.js");
  const { window } = dom;
  const document = window.document;
  const rows = () => [...document.querySelectorAll("tbody tr")];
  return {
    window,
    $: (selector) => document.querySelector(selector),
    names: () => rows().map((row) => row.children[0].textContent),
    shown: () =>
      rows()
        .filter((row) => row.style.display !== "none")
        .map((row) => row.children[0].textContent),
  };
}

const click = (node) => node.dispatchEvent(new node.ownerDocument.defaultView.MouseEvent("click", { bubbles: true }));

test("the tabs filter by every group at once, and the address keeps them", () => {
  const { window, $, shown } = opened();
  assert.deepEqual(shown(), ["b/one", "a/two", "c/three"]);
  click($('.tab[data-value="Rust"]'));
  assert.deepEqual(shown(), ["b/one", "c/three"]);
  assert.equal($('.tab[data-value="Rust"]').getAttribute("aria-pressed"), "true");
  assert.equal($('.tab[data-filter="language"][data-value=""]').getAttribute("aria-pressed"), "false");
  click($('.tab[data-value="tool"]'));
  assert.deepEqual(shown(), ["b/one"]);
  assert.equal(window.location.search, "?language=Rust&kind=tool");
  click($('.tab[data-filter="language"][data-value=""]'));
  click($('.tab[data-filter="kind"][data-value=""]'));
  assert.deepEqual(shown(), ["b/one", "a/two", "c/three"]);
  assert.equal(window.location.search, "");
});

test("a column sorts ascending, then descending, and the address keeps it", () => {
  const { window, $, names } = opened();
  const score = $("th[data-type=number]");
  click(score.querySelector("button"));
  assert.deepEqual(names(), ["c/three", "b/one", "a/two"]);
  assert.equal(score.getAttribute("aria-sort"), "ascending");
  assert.equal($("th[data-type=text]").getAttribute("aria-sort"), null);
  click(score.querySelector("button"));
  assert.deepEqual(names(), ["a/two", "b/one", "c/three"]);
  assert.equal(window.location.search, "?sort=Score&order=descending");
  click($("th[data-type=text] button"));
  assert.deepEqual(names(), ["a/two", "b/one", "c/three"]);
  click($("th[data-type=text] button"));
  assert.deepEqual(names(), ["c/three", "b/one", "a/two"]);
});

test("a view linked to is the one shown", () => {
  const { $, names, shown } = opened("?language=C%2B%2B&sort=Score&order=descending");
  assert.deepEqual(shown(), ["a/two"]);
  assert.deepEqual(names(), ["a/two", "b/one", "c/three"]);
  assert.equal($('.tab[data-value="C++"]').getAttribute("aria-pressed"), "true");
  assert.deepEqual(opened("?sort=Project").names(), ["a/two", "b/one", "c/three"]);
  assert.deepEqual(opened("?sort=Nothing").names(), ["b/one", "a/two", "c/three"]);
});

test("an address that cannot change leaves the filters working, and a page with no index is left alone", () => {
  const { window, $, shown } = opened();
  window.history.replaceState = () => {
    throw new window.DOMException("refused", "SecurityError");
  };
  click($('.tab[data-value="C++"]'));
  assert.deepEqual(shown(), ["a/two"]);
  assert.doesNotThrow(() => opened("", "<!DOCTYPE html><p>a page of the docs</p>"));
});
