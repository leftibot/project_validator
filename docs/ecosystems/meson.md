# Meson

Learn more: [Meson](https://mesonbuild.com/).

A format: `meson.build`, `meson.options` and `meson_options.txt`. Their targets, options and compiler arguments are
read for [C and C++](cpp.md#build-systems), Fortran and Rust; here only the Meson code's hygiene is judged.

## `code-formatting`

meson format (Meson 1.5; `meson fmt` too) with `-q`/`--check-only` or `-d`/`--check-diff`, or muon fmt with `-q` or
`-l`. `-i` rewrites the files and counts only where the job fails on the diff; with none of these options both print
the formatted file. `meson.format` beside the build file holds meson format's settings.

## `static-analysis`

muon analyze.

## `warnings-as-errors`

Meson's own warnings fail CI: `meson setup --fatal-meson-warnings`, or `muon analyze -Werror` or `-W error`
(without it, muon fails only on errors). `werror=true` is the compilers' `-Werror`, judged for the language Meson
builds.

## Not judged

Tests, coverage and the compiled-language checks belong to the language Meson builds.
