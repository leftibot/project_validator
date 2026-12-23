- **`$<$<STREQUAL:$<CXX_COMPILER_ID>,MSVC>:/W4>`:** read as MSVC's, like `$<$<CXX_COMPILER_ID:MSVC>:/W4>`, and a bare
  `$<CXX_COMPILER_ID>` is each compiler's name, not `0`
  ([#819](https://github.com/found-empty/emptyproof/issues/819)).
