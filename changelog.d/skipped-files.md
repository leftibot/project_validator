- **Declarations skipped:** `coverage` skips declarations (`.d.ts`, `.pyi`), naming them; a unit holding only
  declarations is SKIP. Type tests (`*.test-d.ts` run by tsd, `lab -Y` or `vitest --typecheck`; `.pyi` by mypy's
  stubtest) count as tests ([#879](https://github.com/found-empty/emptyproof/issues/879)).
