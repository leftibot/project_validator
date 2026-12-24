- **Declarations skipped:** `coverage` and `sanitizers` skip declarations (`.d.ts`, `.pyi`), naming them; a unit
  holding only declarations is SKIP. Type tests (`*.test-d.ts` with tsd or Vitest typecheck, mypy's stubtest) count as
  tests ([#879](https://github.com/found-empty/emptyproof/issues/879)).
