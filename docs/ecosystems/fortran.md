# Fortran

Learn more: [Fortran](https://fortran-lang.org/).

Recognised by fixed-form (`.f`, `.for`, `.ftn`, `.f77`), free-form (`.f90`, `.f95`, `.f03`, `.f08`, `.f18`) and
preprocessed (`.F`, `.F90`, `.fpp`, `.fypp`) sources, and pFUnit `.pf` files in a Fortran project. Built with fpm
(`fpm.toml`), or CMake or Meson enabling Fortran, read as for [C++](cpp.md#build-systems): `add_compile_options` applies
to Fortran; `CMAKE_CXX_FLAGS` does not.

## `tests-run`

`ctest`, `meson test`, or `fpm test` (test programs in `test/` or `tests/`, and pFUnit tests).

## `coverage`

gcov, gcovr or lcov, as for [C++](cpp.md#coverage).

## `platform-matrix`

The toolchains are compilers: gfortran, Intel's ifx and ifort (`fortran-lang/setup-fortran`'s `compiler: intel`), LLVM's
flang.

## `ci-build-types`

fpm builds its `--profile` (debug by default).

## `compiler-warnings`

Per compiler CI builds with: gfortran `-Wall -Wextra -Wpedantic -Wimplicit-interface`; flang `-pedantic`; ifx and ifort
`-warn all`. On a CI command line, in the build files for that compiler, or from fpm's debug profile (`-Wall -Wextra
-Wimplicit-interface`) unless a command gives its own `--flag` or `FPM_FFLAGS` without `--profile`.

## `warnings-as-errors`

`-Werror` (gfortran, flang), `-warn errors` (ifx, ifort), CMake's `COMPILE_WARNING_AS_ERROR` or Meson's `werror`.

## `hardening`

`-fstack-protector-strong`, `-fcf-protection` and `-fstack-clash-protection` (or GCC's `-fhardened`); ifx takes the
first two. A project with no `program` outside its tests is a library, and skipped.

## `compiler-extensions`

`-std=f2018` or another standard (gfortran, flang), `-stand f18` (ifx, ifort), or Meson's `fortran_std`.

## `code-formatting`

fprettify, with the job failing on `git diff --exit-code`: it has no check mode, and `--diff` and `--stdout` exit 0;
`.fprettify.rc`.

## `static-analysis`

`fortitude check`.

## `copy-paste-detection`

PMD CPD (`pmd cpd`) or jscpd with a `threshold`.

## `function-limits`

lizard.

## `dependency-management`

fpm's `[dependencies]` and `[dev-dependencies]`, CPM, FetchContent or Meson wraps. None has a lock file: pin fpm
dependencies by `tag` or `rev`.

## `dependency-audit`

Skipped: no vulnerability database covers fpm's git dependencies.

## `security-scanning`

Skipped: no known scanner reads Fortran.

## `committed-artifacts`

Object files, libraries, executables, `*.mod`, `*.smod` and a top-level `build/`.

## `vcs-ignore`

`build/`, and `*.mod` or `*.smod`.
