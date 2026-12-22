- **Suppression reasons** ([#711](https://github.com/found-empty/emptyproof/issues/711)): the line above
  a suppression gives its reason only when it is a comment in the file's own language. `#pragma GCC diagnostic push`
  above `#pragma GCC diagnostic ignored`, `#include` above a `#pragma`, and `#[inline]` above `#[allow(...)]` no
  longer count as one, so such a suppression is reported as giving no reason. A comment above an unbroken run of
  directives (`// why`, `#ifdef _MSC_VER`, `#pragma warning(push)`, `#pragma warning(disable : 4702)`), Rust
  attributes or Java annotations gives the reason of each suppression in the run. F#'s `(* ... *)` now counts. Each
  language's comment syntax and run are in `policy/comments.toml`.
