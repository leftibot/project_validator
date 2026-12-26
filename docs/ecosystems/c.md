# C

Learn more: [C](https://en.wikipedia.org/wiki/C_(programming_language)),
[Objective-C](https://en.wikipedia.org/wiki/Objective-C).

Recognised by `.c` sources and the build systems of [C++](cpp.md#build-systems), whose page holds every rule: read `C`
for `CXX` in CMake names (`CMAKE_C_FLAGS`, `CMAKE_C_CLANG_TIDY`). A project of headers alone is C unless its build says
C++ (`project(lib CXX)`). Only the differences are below.

Objective-C (`.m`) is judged here, by its own flags (`CMAKE_OBJC_FLAGS`, `$<COMPILE_LANGUAGE:OBJC>`,
`CMAKE_OBJC_EXTENSIONS`; Meson's `c_std`). MATLAB uses `.m` too, so it counts only in a C or C++ project, or one whose
build files enable Objective-C. cppcheck and dextool do not read it; PMD CPD and jscpd do.

## `tests-run`

As [C++](cpp.md#tests-run).

## `fuzz-testing`

As [C++](cpp.md#fuzz-testing).

## `coverage`

As [C++](cpp.md#coverage).

## `platform-matrix`

As [C++](cpp.md#platform-matrix).

## `ci-build-types`

As [C++](cpp.md#ci-build-types).

## `sanitizers`

As [C++](cpp.md#sanitizers).

## `compiler-warnings`

As [C++](cpp.md#compiler-warnings).

## `warnings-as-errors`

As [C++](cpp.md#warnings-as-errors).

## `compiler-extensions`

`CMAKE_C_EXTENSIONS` off, or Meson `c_std` naming `c17` rather than `gnu17`.

## `out-of-source-build`

As [C++](cpp.md#out-of-source-build).

## `compile-commands`

As [C++](cpp.md#compile-commands).

## `top-level-guard`

As [C++](cpp.md#top-level-guard).

## `hardening`

As [C++](cpp.md#hardening), without the C++ library assertions.

## `mutation-testing`

As [C++](cpp.md#mutation-testing).

## `code-formatting`

As [C++](cpp.md#code-formatting).

## `security-scanning`

As [C++](cpp.md#security-scanning).

## `function-limits`

As [C++](cpp.md#function-limits).

## `static-analysis`

As [C++](cpp.md#static-analysis).

## `copy-paste-detection`

PMD CPD (`pmd cpd`), jscpd with a `threshold`, Duplo, Simian or CCFinderX (`ccfx`).

## `dependency-management`

As [C++](cpp.md#dependency-management).

## `dependency-audit`

As [C++](cpp.md#dependency-audit).

## `committed-artifacts`

As [C++](cpp.md#committed-artifacts).

## `vcs-ignore`

As [C++](cpp.md#vcs-ignore).
