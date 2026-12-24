# Go

Learn more: [Go](https://go.dev/).

Recognised by `.go` sources and `go.mod`.

## `tests-run`

`Test` functions in `*_test.go` files outside `testdata/`, run by `go test`.

## `fuzz-testing`

`func FuzzXxx(f *testing.F)` run by `go test -fuzz=<pattern>`; plain `go test` runs only the seed corpus.
Property-based: rapid, gopter. Seeds in `f.Add` calls or a committed `testdata/fuzz/<FuzzXxx>/` are a kept corpus;
without them, WARN.

## `coverage`

Statements (Go measures nothing finer): `go test` or `go build` with `-cover`, `-coverprofile`, `-covermode` or
`-coverpkg`.

## `platform-matrix`

The toolchains are Go versions.

## `sanitizers`

Any one of `go test -race`, `-asan` or `-msan` is the core; the rest is `-race`, plus `-asan` in a unit with cgo
code (a Go file that imports `"C"`). `-race` and `-asan` cannot share one run.

## `compiler-warnings`

`go vet` and staticcheck (golangci-lint runs both).

## `hardening`

Programs built with `-buildmode=pie`. A module with no `package main` is skipped.

## `mutation-testing`

gremlins (`gremlins unleash`; `.gremlins.yaml`) or go-mutesting. Changes only: `gremlins unleash --diff <branch>`.
gremlins counts only with an efficacy threshold (`--threshold-efficacy` or `unleash.threshold.efficacy`);
go-mutesting never fails on surviving mutants, so it never counts.

## `code-formatting`

gofmt, gofumpt or goimports with `-l` or `-d` and CI failing on output (`test -z "$(gofmt -l .)"`), or `golangci-lint
fmt --diff`. `go fmt` rewrites.

## `function-limits`

lizard, or golangci-lint with `funlen` enabled (its `lines` and `statements` both at 1000 or more is no limit).

## `static-analysis`

golangci-lint (`golangci-lint run`, or `golangci/golangci-lint-action`; `.golangci.yml`, `.toml` or `.json`), go vet or
staticcheck. `linters: default: none` (`disable-all: true`) with none enabled checks nothing.

## `copy-paste-detection`

PMD CPD (`pmd cpd`) or jscpd with a `threshold`.

## `security-scanning`

gosec, or golangci-lint with gosec enabled; semgrep failing on findings (CodeQL warns).

## `dependency-management`

A module that requires others commits `go.sum`. `go mod vendor` output is not hand-committed third-party code.

## `dependency-audit`

govulncheck (or `golang/govulncheck-action`).

## `committed-artifacts`

`*.test`, `*.out` and a top-level `bin/`.

## `vcs-ignore`

`*.test` or `*.out`.
