- **Settings behind a build option:** a sanitizer, `-Werror` or other setting found behind a CMake `option()` that no
  CI build sets is named, with the definition that would build it (`-DENABLE_ADDRESS_SANITIZER=ON`), instead of
  only "no sanitizers found" ([#772](https://github.com/found-empty/emptyproof/issues/772)).
