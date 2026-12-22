- **`cd build && make && cd -` and `pushd`/`popd`:** `cd -` goes back to the folder before and `popd` to the one before
  its `pushd`, so the rest of the script runs where it does; `cd -P dir` and `cd -- dir` go to `dir`
  ([#827](https://github.com/found-empty/emptyproof/issues/827)).
