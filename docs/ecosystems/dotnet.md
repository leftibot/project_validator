# .NET

Learn more: [.NET](https://dotnet.microsoft.com/), [C#](https://learn.microsoft.com/en-us/dotnet/csharp/),
[F#](https://fsharp.org/).

C# and F#, recognised by `.cs` and `.fs` sources and MSBuild project and solution files. Settings are read from project
files and `Directory.Build.props` where CI builds.

## `tests-run`

A test project referencing `Microsoft.NET.Test.Sdk` (or `MSTest.Sdk`) with `[Fact]`, `[Test]` or `[TestMethod]` tests,
run by `dotnet test`, also from a Cake task CI runs (`dotnet cake`).

## `fuzz-testing`

SharpFuzz targets (calling `Fuzzer.Run`, `Fuzzer.OutOfProcess.Run` or `Fuzzer.LibFuzzer.Run`) run by `libfuzzer-dotnet`,
or by `afl-fuzz` with `dotnet` or a `.dll` after `--`. `sharpfuzz` only instruments. Property-based: FsCheck. A
committed corpus directory the run is given (`afl-fuzz -i seeds`), or one restored by `actions/cache`, is a kept
corpus; without one, WARN.

## `coverage`

coverlet (`dotnet test --collect "XPlat Code Coverage"`, `CollectCoverage=true`, a `.runsettings` collector, or the
`coverlet` tool), `dotnet-coverage collect` or `dotnet test --coverage`.

Thresholds: coverlet.msbuild's `Threshold` (`/p:Threshold=80`, or a project property) and the `coverlet` tool's
`--threshold`. They gate the `ThresholdType` given (`--threshold-type`), or by default line, branch and method coverage;
a method's coverage gates no finer than lines. The collector takes no threshold.

## `platform-matrix`

The toolchains are .NET SDK versions.

## `compiler-warnings`

C#: `AnalysisMode` (or `AnalysisLevel`) Recommended or All, `EnforceCodeStyleInBuild`, and `Nullable` `enable`. F#
alone: `<WarnOn>` or `--warnon:`. Not enforced when `RunAnalyzers` is false or an `.editorconfig` or `.globalconfig`
sets `dotnet_analyzer_diagnostic.severity = none` for every C# project.

## `warnings-as-errors`

`TreatWarningsAsErrors` or `-warnaserror`.

Here and in `compiler-warnings`, a setting in a project file counts for that project; in `Directory.Build.props` (or
`Directory.Build.targets`) for the projects below it (docs/reading.md, "Where a build applies a setting"). A `.props`
file a project imports is not read.

## `mutation-testing`

Stryker.NET (`dotnet stryker`; `stryker-config.json`). It counts only with a break threshold above 0 (`--break-at`, `-b`
or `thresholds.break`). Changes only: `--since`.

## `code-formatting`

C#: `dotnet format --verify-no-changes` (`.editorconfig`) or `csharpier check`. F#: `fantomas --check`.

## `function-limits`

C#: lizard. F# is skipped: no known tool.

## `static-analysis`

C#: an analyzer package beyond the SDK's (Roslynator, SonarAnalyzer, StyleCop.Analyzers or Meziantou.Analyzer)
referenced by a project or `Directory.*.props`, with CI building; a unit counts when every C# project in it references
one (a project file for that project, `Directory.Build.props` for those below). F#: FSharpLint
(`dotnet fsharplint lint`).
`RunAnalyzers` or `EnableNETAnalyzers` false, or `AnalysisMode` None, in every C# project turns all analyzers off;
`NoWarn` only the rules it names.

## `copy-paste-detection`

PMD CPD (`pmd cpd`), jscpd with a `threshold`, Duplo, Simian or CCFinderX (`ccfx`).

## `security-scanning`

The analyzers' Security category (`AnalysisModeSecurity`, or `category-Security` severity warning or error in
`.editorconfig` or `.globalconfig`) or Security Code Scan, with CI building; semgrep failing on findings (CodeQL warns).

## `dependency-management`

Committed `packages.lock.json` files.

## `dependency-audit`

`NuGetAuditMode` `all` with CI restoring or building, or `dotnet list package --vulnerable`.

## `license`

`PackageLicenseExpression`.

## `committed-artifacts`

`obj/`, `*.dll`, `*.pdb` and `*.nupkg`.

## `vcs-ignore`

`bin/` or `obj/`.

## Not judged

`hardening`, yet.
