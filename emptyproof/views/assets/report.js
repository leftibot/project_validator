// The HTML report's behaviour: the navigation follows the section on screen, the results filter by status and text
// (kept in the address), a link to a result opens it, links work inside a frame, and the facts (JSON in #facts-data)
// are browsed by kind and searched.
"use strict";

/**
 * A fact as the report writes it: its kind, its origin, a link to the origin if it has one, and its fields.
 * @typedef {{ k: string, o: string, u: string | null, f: Record<string, unknown> }} Fact
 * @typedef {{ facts: Fact[], kinds: [string, number, string][] }} FactData
 */

/**
 * @param {string} tag
 * @param {string} [cls]
 * @param {string} [text]
 */
function element(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

/**
 * The report's elements `selector` finds (each an HTML element).
 * @param {string} selector
 * @param {ParentNode} [root]
 * @returns {HTMLElement[]}
 */
function all(selector, root = document) {
  return /** @type {HTMLElement[]} */ (Array.from(root.querySelectorAll(selector)));
}

/**
 * The report's element of `id`, as the type it is.
 * @template {HTMLElement} T
 * @param {string} id
 * @returns {T}
 */
function byId(id) {
  return /** @type {T} */ (document.getElementById(id));
}

function followSections() {
  const links = all(".topbar nav a");
  const sections = links.map((a) => document.querySelector(/** @type {string} */ (a.getAttribute("href"))));
  function spy() {
    let current = 0;
    sections.forEach((s, i) => {
      if (s && s.getBoundingClientRect().top < 120) current = i;
    });
    links.forEach((a, i) => {
      a.classList.toggle("active", i === current);
      if (i === current) a.setAttribute("aria-current", "true");
      else a.removeAttribute("aria-current");
    });
  }
  document.addEventListener("scroll", spy, { passive: true });
  spy();
}

/** @param {HTMLElement} node */
function visible(node) {
  return node.style.display !== "none";
}

/**
 * @param {Map<string, boolean>} shown
 * @param {HTMLInputElement} search
 */
function filterResults(shown, search) {
  const text = search.value.toLowerCase();
  all("details.check").forEach((d) => {
    const ok =
      shown.get(/** @type {string} */ (d.dataset.status)) !== false &&
      (!text || /** @type {string} */ (d.dataset.search).indexOf(text) >= 0);
    d.style.display = ok ? "" : "none";
  });
  all(".category").forEach((c) => {
    c.style.display = all("details.check", c).some(visible) ? "" : "none";
  });
}

/**
 * The statuses shown, as the address keeps them: `PASS,FAIL`.
 * @param {Map<string, boolean>} shown
 */
function shownList(shown) {
  return Array.from(shown)
    .filter((entry) => entry[1])
    .map((entry) => entry[0])
    .join(",");
}

/**
 * Keeps the filters and the search in the address (`?status=FAIL,WARN&q=gcovr`), so that a view of the results can be
 * linked to and survives a reload; what the report starts with is left out.
 * @param {Map<string, boolean>} shown
 * @param {HTMLInputElement} search
 * @param {string} first the statuses shown at first
 */
function keepState(shown, search, first) {
  const params = new URLSearchParams(location.search);
  if (shownList(shown) === first) params.delete("status");
  else params.set("status", shownList(shown));
  if (search.value) params.set("q", search.value);
  else params.delete("q");
  const query = params.toString();
  try {
    history.replaceState(null, "", (query ? "?" + query : location.pathname) + location.hash);
  } catch {
    // an address that cannot change (a sandboxed frame): the view lasts until the report is left
  }
}

function setUpFilters() {
  /** @type {Map<string, boolean>} */
  const shown = new Map();
  /** @type {HTMLInputElement} */
  const search = byId("result-search");
  const buttons = all(".filter");
  const filter = (/** @type {HTMLElement} */ b) => /** @type {string} */ (b.dataset.filter);
  buttons.forEach((b) => {
    shown.set(filter(b), b.getAttribute("aria-pressed") === "true");
  });
  const first = shownList(shown);
  const params = new URLSearchParams(location.search);
  const status = params.get("status");
  if (status !== null) shown.forEach((_, key) => shown.set(key, status.split(",").includes(key)));
  search.value = params.get("q") || "";
  buttons.forEach((b) => {
    b.setAttribute("aria-pressed", String(shown.get(filter(b))));
    b.addEventListener("click", () => {
      shown.set(filter(b), !shown.get(filter(b)));
      b.setAttribute("aria-pressed", String(shown.get(filter(b))));
      filterResults(shown, search);
      keepState(shown, search, first);
    });
  });
  search.addEventListener("input", () => {
    filterResults(shown, search);
    keepState(shown, search, first);
  });
  filterResults(shown, search);
}

// A link to a result (`#check-coverage`) or to one of its places (`#check-coverage--cpp--root`, a row inside it) opens
// the result, shown even where a filter hides it or its whole category, and brings the place into view. A place with
// no row of its own (a slot of a check that judged the project as a whole) opens its check.
/** @param {boolean} [again] the link was followed again: bring the result itself into view too */
function openLinkedResult(again = false) {
  const id = decodeURIComponent(location.hash.slice(1));
  const target = document.getElementById(id) || document.getElementById(id.split("--")[0]);
  const result = target && target.closest("details.check");
  if (!target || !(result instanceof HTMLDetailsElement)) return;
  result.open = true;
  result.style.display = "";
  /** @type {HTMLElement} */ (result.closest(".category")).style.display = "";
  if (target !== result || target.id !== id || again) target.scrollIntoView();
}

// Links inside the report (upstream #551 N1, N3). Each is followed by its fragment alone, so that it works where the
// report is in a frame (the browser page shows it from `srcdoc`, whose links would load the page around it), and a link
// followed again reopens what the reader closed. In a frame, a link out of the report opens in a tab of its own.
function followLinks() {
  if (window.parent !== window) {
    all("a[href]")
      .filter((a) => !(/** @type {string} */ (a.getAttribute("href")).startsWith("#")))
      .forEach((a) => {
        a.setAttribute("target", "_blank");
        a.setAttribute("rel", "noopener");
      });
  }
  document.addEventListener("click", (event) => {
    const target = event.target;
    const link = target instanceof Element && target.closest('a[href^="#"]');
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const href = /** @type {string} */ (link.getAttribute("href"));
    const current = location.hash;
    if (current !== href) {
      location.hash = href; // the browser scrolls to it, and hashchange opens a result
      return;
    }
    const found = document.getElementById(href.slice(1));
    if (found && !found.closest("details.check")) found.scrollIntoView();
    openLinkedResult(true);
  });
}

class FactBrowser {
  /** @param {FactData} data */
  constructor(data) {
    this.data = data;
    this.kinds = byId("fact-kinds");
    this.list = byId("fact-list");
    this.doc = byId("fact-doc");
    this.page = byId("fact-page");
    /** @type {HTMLInputElement} */
    this.search = byId("fact-search");
    /** @type {HTMLButtonElement} */
    this.previous = byId("fact-prev");
    /** @type {HTMLButtonElement} */
    this.next = byId("fact-next");
    /** @type {string | null} */
    this.kind = null;
    this.offset = 0;
    this.size = 50;
    /** @type {Map<string, string>} */
    this.docs = new Map();
  }

  /**
   * @param {string} name
   * @param {number} count
   * @param {string} title
   * @param {string | null} kind
   */
  kindButton(name, count, title, kind) {
    const button = element("button", kind === null ? "active" : "");
    button.appendChild(element("span", "", name));
    button.appendChild(element("span", "n", String(count)));
    if (title) button.title = title;
    button.addEventListener("click", () => this.pick(kind, button));
    this.kinds.appendChild(button);
  }

  /**
   * @param {string | null} kind
   * @param {HTMLElement} button
   */
  pick(kind, button) {
    this.kind = kind;
    this.offset = 0;
    all("button", this.kinds).forEach((b) => b.classList.toggle("active", b === button));
    this.render();
  }

  matching() {
    const kind = this.kind;
    const text = this.search.value.toLowerCase();
    return this.data.facts.filter((f) => {
      if (kind && f.k !== kind) return false;
      return !text || (f.k + " " + f.o + " " + JSON.stringify(f.f)).toLowerCase().indexOf(text) >= 0;
    });
  }

  /** @param {Fact} fact */
  item(fact) {
    const item = element("div", "fact");
    const head = element("div");
    const fields = element("dl");
    head.appendChild(element("strong", "", fact.k));
    head.appendChild(document.createTextNode(" "));
    if (fact.u) {
      const origin = /** @type {HTMLAnchorElement} */ (element("a", "origin", fact.o));
      origin.href = fact.u;
      origin.target = "_blank";
      origin.rel = "noopener";
      head.appendChild(origin);
    } else {
      head.appendChild(element("span", "origin muted", fact.o));
    }
    Object.entries(fact.f).forEach(([key, value]) => {
      if (value === null || value === "" || value === false || (Array.isArray(value) && !value.length)) return;
      fields.appendChild(element("dt", "", key));
      fields.appendChild(element("dd", "", typeof value === "string" ? value : JSON.stringify(value)));
    });
    item.appendChild(head);
    item.appendChild(fields);
    return item;
  }

  render() {
    const found = this.matching();
    const last = Math.min(this.offset + this.size, found.length);
    this.doc.textContent = this.kind
      ? /** @type {string} */ (this.docs.get(this.kind))
      : "Every fact, in the order the stages found them.";
    this.list.textContent = "";
    found.slice(this.offset, last).forEach((fact) => this.list.appendChild(this.item(fact)));
    this.page.textContent = found.length ? this.offset + 1 + " to " + last + " of " + found.length : "No fact matches.";
    this.previous.disabled = this.offset === 0;
    this.next.disabled = last >= found.length;
  }

  start() {
    this.kindButton("All facts", this.data.facts.length, "", null);
    this.data.kinds.forEach((entry) => {
      this.docs.set(entry[0], entry[2]);
      this.kindButton(entry[0], entry[1], entry[2], entry[0]);
    });
    this.previous.addEventListener("click", () => {
      this.offset = Math.max(0, this.offset - this.size);
      this.render();
    });
    this.next.addEventListener("click", () => {
      this.offset += this.size;
      this.render();
    });
    this.search.addEventListener("input", () => {
      this.offset = 0;
      this.render();
    });
    this.render();
  }
}

// Trees open and close with the arrow keys, as they do elsewhere: on a focused summary, Right opens its details
// and Left closes them, or, already closed, moves to the summary of the details around it.
function walkTreesWithArrows() {
  document.addEventListener("keydown", (event) => {
    const summary = event.target;
    if (!(summary instanceof HTMLElement) || summary.tagName !== "SUMMARY") return;
    const details = /** @type {HTMLDetailsElement} */ (summary.parentElement);
    if (event.key === "ArrowRight" && !details.open) {
      details.open = true;
      event.preventDefault();
    } else if (event.key === "ArrowLeft") {
      const outer = details.parentElement && details.parentElement.closest("details");
      if (details.open) details.open = false;
      else if (outer) /** @type {HTMLElement} */ (outer.querySelector("summary")).focus();
      event.preventDefault();
    }
  });
}

followSections();
followLinks();
walkTreesWithArrows();
setUpFilters();
window.addEventListener("hashchange", () => openLinkedResult());
openLinkedResult();
new FactBrowser(JSON.parse(/** @type {string} */ (byId("facts-data").textContent))).start();
