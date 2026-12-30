# C++

Learn more: [C++](https://isocpp.org/), [Objective-C++](https://en.wikipedia.org/wiki/Objective-C#Objective-C++).

Recognised by `.cpp`, `.cc`, `.cxx`, `.hpp`, `.hh`, `.hxx`, `.ixx` and `.cppm` sources, and by CMake, Meson, Bazel or
Autotools. With no build system, the project is judged as a CMake one. C++ and [C](c.md) are judged separately, each by
its own flags (`CMAKE_CXX_FLAGS`, `$<COMPILE_LANGUAGE:CXX>`; flags for every language count for both). A `.h` or `.inc`
header takes the language of most sources below its nearest directory that has any. The CMake code itself is judged as
[CMake](cmake.md). Objective-C++ (`.mm`) is judged here and Objective-C with [C](c.md), each by its own flags
(`CMAKE_OBJCXX_FLAGS`, `$<COMPILE_LANGUAGE:OBJCXX>`; Meson's `cpp_std`), once the project is C or C++ or its build
files enable them (docs/rules.md section 4).

## Build systems

Build files are read, never run.

- **CMake**: every branch is followed, so a flag under `if(MSVC)` counts for MSVC builds only. Conditions are followed
  up to a bound per command; past it the builds are unknown.
- **Where a flag counts** (docs/rules.md section 4): a unit is covered when every target compiling its sources gets the
  flag. CMake: a directory's flags (`add_compile_options`, `CMAKE_<LANG>_FLAGS`, `add_definitions`, `link_libraries`)
  reach the targets defined at or below it afterwards; a target's PRIVATE flags that target; its PUBLIC and INTERFACE
  flags also the targets linking it, onward over PUBLIC and INTERFACE links, aliases resolved. So flags on an INTERFACE
  target count where targets link it (cmake_template's `myproject_warnings`), and nowhere when nothing does. A target
  belongs where its sources are; one whose sources are not read (a `file(GLOB)` list), to the files below its
  directory. Meson: `add_project_arguments` and `default_options` reach every target, a target's `c_args` that target,
  `declare_dependency(compile_args:)` the targets listing it in `dependencies:`. Presets reach every target. Code no
  read target compiles, Autotools and Bazel `copts` keep the flags of the whole build.
- **Bazel**: the tests are test rules in BUILD files (`cc_test`; a rule tests the language of its sources, else of its
  kind), run by `bazel test` or `bazel coverage`. `--compilation_mode` is the build type (`dbg` Debug, `opt` Release).
  `.bazelrc` options count for the commands they apply to (`common`, each `--config` named), so `--copt=-Werror` there
  counts.
- **Autotools**: the flags `configure.ac` leaves in `CFLAGS`, `CXXFLAGS` and `CPPFLAGS` (assignments,
  `AX_CHECK_COMPILE_FLAG`, `AX_APPEND_COMPILE_FLAGS`, `AX_APPEND_FLAG`, `gl_WARN_ADD`), and `Makefile.am`'s `AM_CFLAGS`,
  `AM_CXXFLAGS`, `AM_CPPFLAGS` and per-target flags. A flag inside `if test "x$GCC" = xyes` counts for GCC-like
  compilers; behind any other test it is an option.
- **Another ecosystem's build** (an R package's `src/`, a gem's `ext/`, a SwiftPM C target, OCaml stubs, cgo; #186): the
  build checks (`ci-build-types`, `compiler-extensions`, `out-of-source-build`, `compile-commands`, `top-level-guard`,
  `vcs-ignore`, `platform-matrix`'s compilers) are skipped. The flags checks read the host's flags: `PKG_CFLAGS`,
  `PKG_CXXFLAGS` and `PKG_CPPFLAGS` in `Makevars`, and what `extconf.rb` adds.

## `tests-run`

- CMake: `enable_testing()` or `include(CTest)`, tests registered (`add_test`, `*_discover_tests`), and CI running
  `ctest`, `cmake --build … --target test` or `cmake --workflow`. With `--build`, `ctest` must list a test.
- Meson: `test()` and `meson test` (or ninja's `test` target).
- Autotools: `TESTS` or `check_PROGRAMS` in a `Makefile.am`, and `make check` (or `distcheck`).
- A test executable (built from sources in a test directory or named like `test_ban.cpp`) that CI runs from the build
  tree (`./build/tests/unit`) or through a custom target. One also built from product sources needs a test option
  (`--run-unittests`; `policy/tests.toml`).
- A module Python imports (`pybind11_add_module`, `nanobind_add_module`) with no C++ tests is tested by the Python tests
  CI runs that import it.

## `fuzz-testing`

libFuzzer (`LLVMFuzzerTestOneInput`) or AFL++ (`__AFL_LOOP`) targets, run by a binary given a libFuzzer option
(`./fuzz_tester -max_total_time=30`), by `afl-fuzz`, or by `ctest` when an `add_test` command passes a libFuzzer option.
Replaying crash files is no run. `ctest`'s `-R`/`-L` and `-E`/`-LE` filters must keep the fuzz test; all four are
matched against its name, as labels are not read. A fuzz test behind a CMake option CI never sets still counts.
Property-based: RapidCheck. A kept corpus: a committed directory the run is given (`./fuzz corpus/`,
`-seed_inputs=`, `afl-fuzz -i seeds`), one restored by `actions/cache`, or ClusterFuzzLite batch mode; else WARN.

## `coverage`

Branches: gcovr with a report other than the default text (`--xml`, `--html`, `--json`, `--sonarqube`,
`--print-summary`, `--txt-metric branch`, or `gcovr.cfg`); lcov or genhtml with `branch_coverage=1` (or `.lcovrc`);
`gcov -b`; `llvm-cov report`, `export` or `show -show-branches`. OpenCppCoverage reports lines only.

Bonus: gcov `--conditions` or `--prime-paths`, lcov `--mcdc-coverage`, `llvm-cov show -show-mcdc`, or the compiler flags
`-fcondition-coverage`, `-fpath-coverage`, `-fcoverage-mcdc`.

## `platform-matrix`

The toolchains are compilers.

## `ci-build-types`

Counted per OS/compiler combination.

## `sanitizers`

AddressSanitizer and UndefinedBehaviorSanitizer (any one alone warns): `-fsanitize=address,undefined` (MSVC
`/fsanitize=address`) in build files or a CI command; cmake_template's `ENABLE_SANITIZER_ADDRESS` and
`ENABLE_SANITIZER_UNDEFINED_BEHAVIOR` on by default or set by CI; Meson's `b_sanitize`; or an R sanitizer image
(`r-devel-san`, `r-devel-gcc-san`, `r-devel-clang-san`: both; `r-devel-ubsan-clang`: UBSan only). MemorySanitizer
(`-fsanitize=memory`, `ENABLE_SANITIZER_MEMORY`, `b_sanitize=memory`) counts where found but is never asked, and does
not stand in for ASan.

ThreadSanitizer (`-fsanitize=thread`, `ENABLE_SANITIZER_THREAD`, `b_sanitize=thread`) counts wherever found, and is
asked too in a unit whose build files show threads: CMake `find_package(Threads)`, `Threads::Threads`,
`${CMAKE_THREAD_LIBS_INIT}` or `pthread` linked; `-pthread` or `-lpthread` in options; Meson `dependency('threads')`;
Bazel `copts` or `linkopts` with them (the list is `policy/threads.toml`). A marker under a condition counts only where
a toolchain it allows can run TSan (`policy/sanitizer_support.toml`): not one in `if(EMSCRIPTEN)` or `if(MSVC)`.
There, ASan and UBSan without TSan warn, suggesting a separate TSan job: TSan cannot share a build with ASan.

## `compiler-warnings`

`-Wall -Wextra -Wpedantic -Wshadow -Wconversion`, plus `/W4` and `/permissive-` when MSVC is in CI.

## `warnings-as-errors`

`-Werror`, `/WX` or `COMPILE_WARNING_AS_ERROR` (Meson `werror=true`) in at least one configuration.

## `compiler-extensions`

`CMAKE_CXX_EXTENSIONS` off, or Meson `cpp_std` naming `c++20` rather than `gnu++20`.

## `out-of-source-build`

A CMake file compares `CMAKE_SOURCE_DIR` (or `PROJECT_SOURCE_DIR`) with the binary directory and stops with
`message(FATAL_ERROR)`, or sets `CMAKE_DISABLE_IN_SOURCE_BUILD` or `CMAKE_DISABLE_SOURCE_CHANGES`. Meson passes.

## `compile-commands`

`CMAKE_EXPORT_COMPILE_COMMANDS` on in CMake files, a preset or the command line. Meson passes.

## `top-level-guard`

An `if()` on `PROJECT_IS_TOP_LEVEL` (or `<project>_IS_TOP_LEVEL`, or `CMAKE_SOURCE_DIR STREQUAL PROJECT_SOURCE_DIR`), a
`cmake_dependent_option` on it, or Meson's `meson.is_subproject()`. What the guard holds is not checked.

## `hardening`

`_FORTIFY_SOURCE`, `-fstack-protector-strong`, `-fcf-protection`, `-fstack-clash-protection` and `_GLIBCXX_ASSERTIONS`
or `_LIBCPP_HARDENING_MODE` (or GCC's `-fhardened`), plus `/sdl /guard:cf /DYNAMICBASE /CETCOMPAT` when MSVC is in CI.

## `mutation-testing`

Mull (`mull-runner`; `mull.yml`; building with its compiler plugin is no run), dextool (`dextool mutate`;
`.dextool_mutate.toml`) or, for C and C++, mutant_strain (`mutant_strain run`; `mutant_strain.toml`). Only
mutant_strain has a changes-only mode (`--since <ref>`). `mull-runner` fails on surviving mutants unless
`--allow-surviving` (or `--mutation-score-threshold 0`); mutant_strain fails only below a `--threshold` above 0;
`mull-cxx` and dextool never do, so they never count.

## `code-formatting`

A `.clang-format` at or above the code, checked by `clang-format --dry-run -Werror`, `git clang-format --diff`,
run-clang-format, `DoozyX/clang-format-lint-action`, `jidicula/clang-format-action` or the clang-format pre-commit hook.
Artistic Style (`.astylerc`) and uncrustify (`uncrustify.cfg`, `--check`) count but are not suggested.

## `security-scanning`

semgrep failing on findings (CodeQL warns).

## `function-limits`

lizard, or clang-tidy with `readability-function-size` enabled in `.clang-tidy` with a positive `LineThreshold` or
`StatementThreshold`.

## `static-analysis`

clang-tidy and cppcheck: run directly (`run-clang-tidy` too), by `cpp-linter/cpp-linter-action`,
`ZedThree/clang-tidy-review` or `deep5050/cppcheck-action`, by a CI build with `CMAKE_CXX_CLANG_TIDY` or
`CMAKE_CXX_CPPCHECK` set, or by a custom target CI builds. Set in CMake files, the variable or target property
(`CXX_CLANG_TIDY`) counts where the build applies it, as flags do: a unit counts when every target compiling its sources
gets it. clang-tidy needs its checks chosen in a `.clang-tidy`. The Clang Static Analyzer counts as
`scan-build --status-bugs`; plain `scan-build` and Coverity Scan only report, and warn.

## `copy-paste-detection`

PMD CPD (`pmd cpd`), jscpd with a `threshold`, Duplo, Simian or CCFinderX (`ccfx`).

## `dependency-management`

CPM, FetchContent, vcpkg (`vcpkg.json`), Conan (`conanfile.txt`, `conanfile.py`) or Meson wraps (`subprojects/*.wrap`).

## `dependency-audit`

osv-scanner or `trivy fs`, which read Conan's `conan.lock`. Asked where Conan declares dependencies; without a
`conan.lock` beside the recipe they read nothing, so the check fails, saying to commit one. Dependencies only CPM,
FetchContent, vcpkg or Meson wraps declare no known auditor reads, so the check skips, saying so.

## `committed-artifacts`

`*.o`, `*.obj`, `*.a`, `*.lib`, `*.so`, `*.dylib`, `*.dll`, `*.exe`, `*.pdb`, `CMakeCache.txt`, `CMakeFiles/`,
`CMakeUserPresets.json`, and a top-level `build/`, `out/` or `builddir/`.

## `vcs-ignore`

`build/` or `out/`.
