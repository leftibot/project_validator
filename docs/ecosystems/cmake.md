# CMake

Learn more: [CMake](https://cmake.org/).

A format: `CMakeLists.txt` and `*.cmake`. Their flags, targets, presets and build types are read for [C and
C++](cpp.md); here only the CMake code's hygiene is judged.

## `code-formatting`

gersemi (`--check`, not `--diff` alone, which exits 0; `.gersemirc`) or cmake-format (`--check`;
`.cmake-format.yaml`, `.json` or `.py`).

## `static-analysis`

cmake-lint (cmakelang, configured like cmake-format) or cmakelint (`.cmakelintrc`).

## `warnings-as-errors`

CMake's developer warnings fail CI: `cmake -Werror=dev`, or `"errors": {"dev": true}` in the CI configure preset.

## Not judged

Tests, coverage and the compiled-language checks belong to the language CMake builds.
