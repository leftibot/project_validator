- **Go sanitizers by the rules:** a unit with cgo code (a Go file importing `"C"`) and only `-race` warns, naming
  `go test -asan`; `-asan` or `-msan` alone warns, naming `-race`
  ([#873](https://github.com/found-empty/emptyproof/issues/873)).
