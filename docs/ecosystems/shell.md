# Shell

Learn more: [PowerShell](https://learn.microsoft.com/en-us/powershell/),
[Shell](https://en.wikipedia.org/wiki/Unix_shell), [Zsh](https://zsh.sourceforge.io/Doc/).

Shell (`.sh`, `.bash`, `.bats`), Zsh (`.zsh`, `.zsh-theme`, `.zunit`) and PowerShell (`.ps1`, `.psm1`), and
suffixless scripts whose shebang names a shell (zsh: Zsh) or `pwsh`. Helper scripts make Shell one of the project's
languages: `--auxiliary shell` turns its failures into warnings. Zsh is a language of its own: shellcheck cannot read
it, so it is not asked `static-analysis` or `warnings-as-errors` (docs/rules.md section 8).

## `tests-run`

Shell: bats (`*.bats`), shellspec (`spec/*_spec.sh`) or shunit2 (`*_test.sh` sourcing shunit2) tests run by `bats`,
`shellspec` or the shunit2 script; urchin tests (suffixless scripts under `test/`) run by `urchin`. Zsh: zunit tests
(`*.zunit`) run by `zunit`. PowerShell: Pester tests (`*.Tests.ps1`) run by `Invoke-Pester`.

## `coverage`

Shell: kcov, lines (`kcov --include-path=src coverage bats tests`, or `shellspec --kcov`). PowerShell: Pester,
statements (`Invoke-Pester -CodeCoverage <scripts>`, `-CI`, or `CodeCoverage.Enabled = $true` in a
`New-PesterConfiguration`).

## `code-formatting`

Shell and Zsh: `shfmt -d` or `-l`; settings in `.editorconfig`. PowerShell: does not apply (no tool checks without rewriting).

## `static-analysis`

Shell: shellcheck (or `ludeeus/action-shellcheck`, `reviewdog/action-shellcheck`,
`redhat-plumbers-in-action/differential-shellcheck`; `.shellcheckrc`). PowerShell: PSScriptAnalyzer
(`Invoke-ScriptAnalyzer`, or `microsoft/psscriptanalyzer-action`; `PSScriptAnalyzerSettings.psd1`).

## `copy-paste-detection`

jscpd with a `threshold`.

## `compiler-warnings`

Strict mode in every script with a shebang, and every `.ps1`: `set -euo pipefail` (bash, zsh), `set -eu` (sh),
`Set-StrictMode -Version Latest` and `$ErrorActionPreference = 'Stop'` (PowerShell). A script that goes on after a
failing command (no `-e`; PowerShell: no `$ErrorActionPreference = 'Stop'`) FAILs; one lacking only the rest (`-u`,
pipefail; `Set-StrictMode`) WARNs. Flags in the shebang count, past `env`'s own options:
`#!/usr/bin/env -S bash -euo pipefail` is strict.

## `warnings-as-errors`

Shell: shellcheck fails on any finding; Differential ShellCheck, failing only on new ones, is not enforced. PowerShell:
`Invoke-ScriptAnalyzer -EnableExit`.

## Not judged

`platform-matrix` (no shell version CI names); `function-limits`, `hardening`, `dependency-audit` and the rest (no
tool).
