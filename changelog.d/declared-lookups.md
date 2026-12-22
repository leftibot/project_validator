- **`export CC=$(which gcc)`:** a program lookup stands for the program when it is declared (`export`, `declare`,
  `readonly`, `local`), quoted (`$(which "gcc")`) or has its errors redirected
  ([#824](https://github.com/found-empty/emptyproof/issues/824)).
