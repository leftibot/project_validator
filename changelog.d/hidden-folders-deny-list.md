- **Code in any hidden folder:** every hidden folder is read but those holding tool state, caches or installed
  packages (`policy/hidden_directories.toml`), so `.travis/`, `.scripts/` and `.config/` code is judged
  ([#810](https://github.com/found-empty/emptyproof/issues/810)).
