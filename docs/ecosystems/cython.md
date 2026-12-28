# Cython

Learn more: [Cython](https://cython.org/), [cython-lint](https://github.com/MarcoGorelli/cython-lint).

Recognised by `.pyx` modules, `.pxd` declarations and `.pxi` includes. They are built by the Python package around
them, which the [Python](python.md) profile judges: its build, tests and coverage.

## `static-analysis`

cython-lint (pycodestyle's checks, unused names and imports), with its defaults.

## Not judged

`tests-run` and `coverage`: Cython modules are tested by the Python package's tests. `code-formatting`: no formatter
for Cython is in common use. `compiler-warnings`: neither Cython's warnings nor the C compiler's on its output are
read.
