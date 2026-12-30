- **A CMake cache variable that is off no longer counts as on:** flags behind `set(X OFF CACHE BOOL "")` count only
  where a CI configure passes `-DX=ON`, as behind `option(X "" OFF)`
  ([#996](https://github.com/found-empty/emptyproof/issues/996)).
