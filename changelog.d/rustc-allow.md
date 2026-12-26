- **An unprefixed `#[allow]` is rustc's everywhere:** `#[allow(dead_code)]` (and the unprefixed lints of a mixed
  `#[allow(unused_variables, clippy::all)]`) weakens rustc rather than clippy, is
  listed under rustc without a clippy run, and finds bugs (rustc has no table of non-bug lints). The report also
  lists a suppression where a tool obeying its syntax runs (`# type: ignore` under pyright)
  ([#898](https://github.com/found-empty/emptyproof/issues/898)).
