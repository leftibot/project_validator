"""TypeScript: shares the JavaScript profile's platform and tools, plus type checking (tsc, deno check). A
package.json `main` naming published JavaScript does not make it a JavaScript project."""

from __future__ import annotations

from emptyproof.ecosystems.javascript import TS_SUFFIXES, TYPESCRIPT, ecmascript_ecosystem

TYPESCRIPT_ECOSYSTEM = ecmascript_ecosystem(TYPESCRIPT, "https://www.typescriptlang.org/", TS_SUFFIXES)
