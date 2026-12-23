- **Meson build files** ([#892](https://github.com/found-empty/emptyproof/issues/892)): `meson.build`,
  `meson.options` and `meson_options.txt` are now a format, judged beside the language they build: `code-formatting`
  by meson format (`--check-only`, `--check-diff`) or muon fmt (`-q`, `-l`), `static-analysis` by muon analyze, and
  `warnings-as-errors` by `meson setup --fatal-meson-warnings` or `muon analyze -Werror`.
