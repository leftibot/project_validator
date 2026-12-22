- **`make test` and `ninja test` in a CMake build tree:** the `test` target of a build tree the job configures with
  CMake runs CTest, as `cmake --build build --target test` does; `ninja test` there is no longer credited to Meson
  ([#798](https://github.com/found-empty/emptyproof/issues/798)).
