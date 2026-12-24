# Ruby

Learn more: [Ruby](https://www.ruby-lang.org/).

Recognised by `.rb` sources and Bundler (`Gemfile`). Tools count run directly, through `bundle exec`, or as Rakefile
tasks CI runs (`RuboCop::RakeTask`, `standard/rake`, test tasks).

## `tests-run`

`spec/**/*_spec.rb` or `test/**/*_test.rb` files run by rspec, `rake test` or `spec`, `rails test`, `ruby
test/test_x.rb`, or the project's own runner script (requiring `minitest/autorun`, `test/unit` or `rspec/autorun`); or
Cucumber features run by `cucumber`.

## `coverage`

SimpleCov with `enable_coverage :branch` (in `.simplecov` or a test helper), with CI running the tests.
A start, a `require "simplecov"` or `enable_coverage` behind an environment guard (`if ENV["COVERAGE"]`) counts only
where the test command's environment meets it; UNKNOWN where the job's environment doesn't settle it.

Thresholds: `minimum_coverage` and `minimum_coverage_by_file`, for lines (`minimum_coverage 90`) or per criterion
(`line: 90, branch: 80`); a branch minimum gates only when SimpleCov counts branches. A guard counts as above.

## `platform-matrix`

The toolchains are Ruby versions and implementations.

## `compiler-warnings`

Warnings on while testing (`ruby -w`, `RUBYOPT=-w`, `$VERBOSE = true`, RSpec's `--warnings` or `config.warnings`, a test
task's `warning = true`), and RuboCop or Standard running.

## `type-checking`

Sorbet (`srb tc`) or Steep (`steep check`). Strict mode: `# typed: strict` sigils, or `D::Ruby.strict` in a Steepfile.

## `mutation-testing`

mutant (`mutant run`; `.mutant.yml`, `mutant.yml` or `config/mutant.yml`); it fails on an alive mutation. Changes only:
`--since <revision>`.

## `code-formatting`

RuboCop without `-a` or `-A`, Standard without `--fix`, or `stree check`.

## `function-limits`

lizard, or RuboCop's `Metrics/MethodLength` (on by default; Standard turns Metrics cops off).

## `static-analysis`

RuboCop or Standard, or Reek. Autocorrecting (`-a`, `-A`, `-x`, `--fix`) whose fixes nothing keeps is WARN
(docs/rules.md section 8, fix mode).

## `copy-paste-detection`

PMD CPD (`pmd cpd`), jscpd with a `threshold` or Simian.

## `security-scanning`

brakeman, or RuboCop (its Security cops are on by default); semgrep failing on findings (CodeQL warns).

## `dependency-management`

A committed `Gemfile.lock`, unless the project is a gem (has a gemspec).

## `dependency-audit`

bundler-audit.

## `license`

The gemspec's `license` or `licenses`.

## `committed-artifacts`

`.bundle/`, `*.gem`, and a top-level `coverage/` or `pkg/`. A committed `vendor/bundle/` is `dependency-management`'s.

## `vcs-ignore`

`.bundle/` or `vendor/bundle/`.
