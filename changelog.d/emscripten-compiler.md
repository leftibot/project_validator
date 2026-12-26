- **Emscripten is its own compiler:** a WebAssembly job (`emcc`, `emcmake`, the emsdk action) is `linux / emscripten`,
  not `linux / clang`, and is asked for build types like any other combination
  ([#725](https://github.com/found-empty/emptyproof/issues/725)).
