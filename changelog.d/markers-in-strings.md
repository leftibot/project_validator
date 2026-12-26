- **Markers in strings:** a suppression marker inside a string literal (`"x  # noqa"`, `"// NOLINT"`), a Ruby or PHP
  heredoc, or a Ruby percent literal (`%q(...)`) is no suppression; `policy/comments.toml` gains each language's
  string literals, and Ruby's `=begin` comments. Score version 52
  ([#969](https://github.com/found-empty/emptyproof/issues/969)).
