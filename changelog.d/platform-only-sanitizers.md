- **Sanitizers on platform-only code:** `sanitizers` judges code the CMake or Meson build adds only on some platforms
  by the CI jobs on those platforms: none running a sanitizer fails, one its toolchains support but none runs warns,
  and code whose toolchain runs none is skipped, saying so ([#694](https://github.com/found-empty/emptyproof/issues/694)).
