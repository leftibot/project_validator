// The repository's files over HTTP, for the browser tests: the page needs a server (a worker does not start from
// file://). Only GET of files below the repository; the port is the first argument.
import { createReadStream, statSync } from "node:fs";
import { createServer } from "node:http";
import path from "node:path";
import { ROOT } from "./checkout.mjs";

const TYPES = { ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css" };

// The files the site copies beside the page from the package (tests/build_site.py): theme.css and theme.js.
const ASSETS = path.join(ROOT, "emptyproof", "views", "assets");

/** The file a request names, or the package's asset the site puts there. */
function located(pathname) {
  const file = path.join(ROOT, pathname);
  const copied = path.join(ASSETS, path.basename(pathname));
  const exists = (candidate) => statSync(candidate, { throwIfNoEntry: false })?.isFile();
  return !exists(file) && pathname.startsWith("/web/") && exists(copied) ? copied : file;
}

createServer((request, response) => {
  const file = located(decodeURIComponent(new URL(request.url, "http://localhost").pathname));
  const found = file.startsWith(ROOT + path.sep) && statSync(file, { throwIfNoEntry: false })?.isFile();
  if (!found) {
    response.writeHead(404).end();
    return;
  }
  response.writeHead(200, { "Content-Type": TYPES[path.extname(file)] || "application/octet-stream" });
  createReadStream(file).pipe(response);
}).listen(Number(process.argv[2]));
