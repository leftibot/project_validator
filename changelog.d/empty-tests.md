- **A test with an empty body is no test**
  ([#583](https://github.com/found-empty/emptyproof/issues/583)): a file whose tests all have empty
  bodies (Rust `#[test] fn t() {}`, JUnit `@Test void t() {}`, GoogleTest `TEST(A, B) {}`, pytest
  `def test_t(): pass`, and Go, C#, Swift, Catch2, doctest, Boost.Test, Jest, Vitest and Mocha tests) holds no test,
  nor does a CTest registration whose executable is built only from such sources; tests-run says which files they
  are. How each framework declares a test is `test_declarations` in `policy/tests.toml`. A test with one statement
  counts, as does a file one of whose tests has a body.
