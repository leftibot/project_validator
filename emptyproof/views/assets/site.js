// The documentation site's behaviour, on the project reports' index (upstream #455, #551 N7): the tabs filter the rows
// by every group at once, a column's button sorts the rows by it (ascending, then descending when clicked again), and
// both are kept in the address (`?language=Rust&sort=Score&order=descending`), so that a view can be linked to.
"use strict";

/** @param {URLSearchParams} params the view, kept in the address */
function keepView(params) {
  const query = params.toString();
  try {
    history.replaceState(null, "", (query ? "?" + query : location.pathname) + location.hash);
  } catch {
    // an address that cannot change: the view lasts until the page is left
  }
}

/**
 * Shows the rows every filter keeps, and presses the tab of each filter.
 * @param {HTMLElement[]} tabs
 * @param {HTMLTableSectionElement} body
 * @param {Map<string, string>} filters the value each group is filtered by ("" for every one)
 */
function filterRows(tabs, body, filters) {
  tabs.forEach((tab) => tab.setAttribute("aria-pressed", String(filters.get(filterGroup(tab)) === filterValue(tab))));
  Array.from(body.rows).forEach((row) => {
    const shown = Array.from(filters).every(([key, wanted]) => !wanted || row.getAttribute("data-" + key) === wanted);
    row.style.display = shown ? "" : "none";
  });
}

/** @param {HTMLElement} tab */
function filterGroup(tab) {
  return /** @type {string} */ (tab.dataset.filter);
}

/** @param {HTMLElement} tab */
function filterValue(tab) {
  return /** @type {string} */ (tab.dataset.value);
}

/** @param {HTMLElement} head */
function labelOf(head) {
  return String(head.textContent).trim();
}

/**
 * Sorts the rows by the column of `head`: a number column by its cells' `data-sort`, the rest by their text.
 * @param {HTMLElement[]} heads
 * @param {HTMLTableSectionElement} body
 * @param {HTMLElement} head
 * @param {boolean} up
 */
function sortRows(heads, body, head, up) {
  const index = heads.indexOf(head);
  const number = head.dataset.type === "number";
  heads.forEach((other) => other.removeAttribute("aria-sort"));
  head.setAttribute("aria-sort", up ? "ascending" : "descending");
  const key = (/** @type {HTMLTableRowElement} */ row) => {
    const cell = /** @type {HTMLElement} */ (row.cells.item(index));
    return number
      ? parseFloat(/** @type {string} */ (cell.dataset.sort))
      : String(cell.textContent).trim().toLowerCase();
  };
  Array.from(body.rows)
    .sort((x, y) => {
      const order = number ? Number(key(x)) - Number(key(y)) : String(key(x)).localeCompare(String(key(y)));
      return up ? order : -order;
    })
    .forEach((row) => body.appendChild(row));
}

function setUpIndex() {
  const table = document.querySelector("table.reports");
  if (!(table instanceof HTMLTableElement)) return;
  const body = table.tBodies[0];
  const tabs = /** @type {HTMLElement[]} */ (Array.from(document.querySelectorAll(".tabs .tab")));
  const heads = /** @type {HTMLElement[]} */ (Array.from(table.querySelectorAll("th")));
  const params = new URLSearchParams(location.search);
  /** @type {Map<string, string>} */
  const filters = new Map();
  tabs.forEach((tab) => {
    filters.set(filterGroup(tab), params.get(filterGroup(tab)) || "");
    tab.addEventListener("click", () => {
      filters.set(filterGroup(tab), filterValue(tab));
      if (filterValue(tab)) params.set(filterGroup(tab), filterValue(tab));
      else params.delete(filterGroup(tab));
      filterRows(tabs, body, filters);
      keepView(params);
    });
  });
  setUpSorting(heads, body, params);
  filterRows(tabs, body, filters);
}

/**
 * Each column's button sorts by it, and the order the address names is the one shown.
 * @param {HTMLElement[]} heads
 * @param {HTMLTableSectionElement} body
 * @param {URLSearchParams} params
 */
function setUpSorting(heads, body, params) {
  heads.forEach((head) => {
    /** @type {HTMLElement} */ (head.querySelector("button")).addEventListener("click", () => {
      const up = head.getAttribute("aria-sort") !== "ascending";
      sortRows(heads, body, head, up);
      params.set("sort", labelOf(head));
      params.set("order", up ? "ascending" : "descending");
      keepView(params);
    });
  });
  const sorted = heads.find((head) => labelOf(head) === params.get("sort"));
  if (sorted) sortRows(heads, body, sorted, params.get("order") !== "descending");
}

setUpIndex();
