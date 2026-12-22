- **`add_subdirectory(sub)` then `set(CMAKE_CXX_FLAGS -Wall)`:** `-Wall` no longer reaches the targets of `sub`, which
  has the values it saw when added, as CMake copies them
  ([#818](https://github.com/found-empty/emptyproof/issues/818)).
