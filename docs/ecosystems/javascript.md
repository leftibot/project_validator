# JavaScript

Learn more: [JavaScript](https://developer.mozilla.org/en-US/docs/Web/JavaScript).

Recognised by `.js`, `.mjs`, `.cjs` and `.jsx` sources, a `package.json` naming an entry point (`main`, `module`,
`exports`, `bin`), or `deno.json`. In a project with [TypeScript](typescript.md) sources, tool configuration
(`eslint.config.js`, `vite.config.mjs`) and a `main` do not make it a JavaScript project. Package scripts and Deno tasks
CI runs are read.

## `tests-run`

`*.test.*`, `*.spec.*`, `*_test.*`, `__tests__/` or top-level `test/` files run by jest, vitest (or `vp test`), mocha,
ava, borp, qunit, `node --test`, `deno test`, `bun test`, playwright or a package script (`npm test`). Type tests
(`*.test-d.ts`, run by tsd, `lab -Y` or `vitest --typecheck`) are the tests of declarations (`.d.ts`).

## `fuzz-testing`

Jazzer.js targets (an exported `fuzz` function, or `it.fuzz(` tests) run by `npx jazzer <target>`, or by `jest` with
`JAZZER_FUZZ=1` in the environment. Property-based: fast-check. A committed corpus directory `jazzer` is given, or one
restored by `actions/cache`, is a kept corpus; without one, WARN.

## `coverage`

c8, nyc, Jest or Vitest with `--coverage` (or `collectCoverage: true`, coverage `enabled: true`, in their
configuration), `deno test --coverage` or `node --test --experimental-test-coverage`. `bun test --coverage` counts lines
only. Declarations (`.d.ts`, `.d.mts`, `.d.cts`) are skipped, named.

## `platform-matrix`

The toolchains are Node.js, Deno or Bun versions. A JavaScript action's self-test (`uses: ./`) runs on the Node its
`action.yml` names. Browser code (a page loads a product source, or `package.json` names `browser` or `browserslist`;
and it has no `bin`) needs 2 browser engines (Chromium, Firefox, WebKit) instead, from the browsers its tests run in:
Playwright, Cypress, Karma, Web Test Runner, Vitest's browser mode or TestCafe.

## `compiler-warnings`

A linter: eslint, `biome lint` or `biome ci`, `deno lint`, or oxlint.

## `warnings-as-errors`

`eslint --max-warnings 0`, `biome ci` or `--error-on-warnings`, `deno lint`, or `oxlint --deny-warnings`.
`standard` alone WARNs: it fails on every error, but a rule in its transition period only warns, and no
setting changes that (the core, not the rest).

## `mutation-testing`

StrykerJS (`stryker run`; `stryker.config.*` or `stryker.conf.*`, or the file `stryker run` names). It counts only
with `thresholds.break` above 0, which fails a run below that score. Changes only: `--incremental`.

## `code-formatting`

`prettier --check` or `-l` (`.prettierrc*`, `prettier.config.*`, or package.json's `prettier`), `biome format`, `biome
check` or `biome ci` without `--write`, `deno fmt --check`, `dprint check` or `oxfmt --check`.

## `function-limits`

lizard, or eslint with `max-lines-per-function` on.

## `static-analysis`

eslint (or `next lint`, xo), oxlint, `biome lint` / `check` / `ci`, or `deno lint`.

## `copy-paste-detection`

PMD CPD (`pmd cpd`), jscpd with a `threshold` or Simian.

## `security-scanning`

eslint with `eslint-plugin-security` or `@microsoft/eslint-plugin-sdl`; semgrep failing on findings (CodeQL warns).

## `dependency-management`

A committed `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, `bun.lockb` or
`deno.lock`, libraries included.

## `dependency-audit`

`npm audit` (not `npm audit signatures`), `pnpm audit`, `yarn npm audit`, `yarn audit` or `bun audit`.

## `license`

`license` in `package.json`.

## `committed-artifacts`

`node_modules/`, a top-level `coverage/` and `*.tsbuildinfo` (not `dist/`, which a JavaScript GitHub Action commits).

## `vcs-ignore`

`node_modules/`.
