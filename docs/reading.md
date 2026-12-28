# What the reader settles

The readers turn a repository into facts: what each command runs and where, which files a build compiles, and which
code a run or a setting reaches. [rules.md](rules.md) judges those facts. What is read here can change the facts a
project yields, never the verdict the same facts get.

## What a build compiles

A product source file is compiled unless no target lists it, every target listing it is behind an option no CI
configure turns on, or it is in a CMake project of its own (an `examples/CMakeLists.txt` the root never adds) that no CI
job configures (#717). Headers and templates are compiled where they are included.

- It is said only where the build files settle it: CMake alone may build the language
  (`policy/compiled_sources.toml` names the build systems that compile no C or C++), no build file names the file and
  no source includes it.
- A switch nothing settles, a job whose compiler is not known, a project CI does not configure and a configure of a
  folder that is no CMake project as read hold nothing against a target.
- A target's source entry that names no file (a glob's variable, a variable nothing read sets, a generator expression)
  may be any file: with one in the build, whether such a file is compiled is UNKNOWN, naming the files and the targets;
  with no file to name, nothing is unknown. An entry whose file name is literal (`${dep_SOURCE_DIR}/dep.cpp`) can only
  be a file of that name.

## Where a build applies a setting

- CMake: a directory's settings (`add_compile_options`, `CMAKE_<LANG>_FLAGS`, `add_definitions`, `link_libraries`)
  reach the targets defined at or below it afterwards; `target_compile_options` PRIVATE that target; PUBLIC and
  INTERFACE travel along `target_link_libraries` (one hop over a PRIVATE link, onward over PUBLIC or INTERFACE);
  aliases resolve; conditions are kept. A target belongs where its sources are, or with sources not read, to the
  files below its directory. One whose sources are all read and none a file of the project's own (a fetched
  dependency's, the build directory's, vendored code) compiles none of it: a setting need not reach it. Only
  targets the build files define count (not a function nothing calls).
- Meson: `add_project_arguments` the whole project, a target's `c_args`/`cpp_args` that target,
  `declare_dependency(compile_args:)` the targets using it through `dependencies:`.
- Cargo: `[lints]` its own package, `[workspace.lints]` only members with `lints.workspace = true`, Cargo
  configuration (`.cargo/config`) everything below. MSBuild: `Directory.Build.props` the projects below, a project
  file itself.
- Bazel: `.bazelrc` everything. Other ecosystems keep code reach ([rules.md](rules.md#4-units-languages-reach)).
- Known limits: code no read target compiles keeps every setting of its build, unless the rule above names it;
  Bazel `copts`, Autotools and Make flags count build-wide; a `.props` file a project imports is not read; a
  CMake function past its call limit sets nothing for the later targets.

## Commands, scripts and conditions

- A variable assigned a program lookup (`$(which X)`, `$(command -v X)`, `$(type -P X)`) stands for X. No other
  command substitution is read.
- A command in a command substitution (`echo "$($X -N)"`) takes the variables' values where it runs, as any other
  command does (#800).
- An array assigned words (`cmd=(ctest -C Release)`, `cmd+=(-L unit)`) stands for them in `"${cmd[@]}"`, as a
  scalar does in `$cmd`; one that cannot be followed is unknown, as a scalar is (#768).
- Shell tests `[ -n/-z "$X" ]`, `[[ ]]`, `test`, and `=`/`==`/`!=` against literals are evaluated when X is known
  unset (a GitHub job never sets it) or holds a literal; only the branch they settle runs, its command
  substitutions included (#776). Other tests leave either branch possible (lazygit's coverage branch).
  `RUNNER_OS` holds the name of the OS the job's runner settles (`Linux`, `Windows`, `macOS`), in the step's script
  and in the scripts it runs (#766).
- A Make target with no rule that names a checked-in file (redis `make commands.def` via `.DEFAULT:`) is
  regeneration: no unknown. `.DEFAULT:` recipes are not interpreted. (For now.)
- make's `$(eval …)` in a recipe gives the shell nothing to run. What it assigns is state of the running make and is
  not followed: a later reference keeps the value the makefile gives outside recipes (#743).
- A command run after `cd` to an absolute or home folder runs outside the project, except in a build folder the job
  configures from the project (`cmake -S . -B /tmp/build`, `meson setup --wipe /tmp/build`, or `cmake
  "$GITHUB_WORKSPACE"` run there): that folder is the project's wherever it is, as `build/` is (#770).
- A folder outside the workspace where a job checks the change out by git (`git fetch` of the pull request's head,
  `git checkout ${{ github.sha }}`) is the project: commands run there, and below, run in the project's folders
  (OpenStudio's self-hosted clone, #771).
- A command a GitHub job runs where another repository is checked out runs outside the project, as `cd /tmp && …`
  does: the workspace root after `actions/checkout` with a `repository:` named in full that is not the project's
  and no `path:`, else its `path:` folder. A repository an expression names may be the project's (#742).
- A GitHub job whose every `actions/checkout` names another repository has none of the project's sources: it is no
  platform the project is built on. A job that checks nothing out may test what another job built (#746).
- A `tsc` run reads one project file: the one `-p` or `-b` names, else the nearest `tsconfig.json`. Its `files`,
  `include` and `exclude` alone decide what the run reaches, each inherited through local `extends` where the file
  does not set it (an empty list sets it), a later base before an earlier one. A base's patterns are relative to the
  base; those under `${configDir}`, to the project file read. Other project files in the folder are not read (#755).
  For `data-wellformed`, the project file read is parsed in CI, whatever its name (#946).
- A word after an option is the option's value only where the program's options are listed
  (`policy/inert_commands.toml`, from each parser's source; a subcommand's list, such as `cargo test`, before the
  program's). After an unlisted program's option, a word naming project code may be its value or a path: the run
  reaches it or all its code, UNKNOWN. A bare word naming nothing (`ruff check gone`) is no path of a tool given only
  paths, so the run is inert (#757).
- A run given its files by a listing (`git ls-files`, `find`; through `xargs`, `-exec` or `$(...)`) reaches what
  the listing names. `git diff --name-only` lists some of the files under its paths (the words after `--`, else
  those from the first that ends in `/`), and a `grep` lets through some of a listing: which files is UNKNOWN, and
  no file outside the listing's paths is reached (#787).
- In a `for` loop, its variable is one of the loop's words (`for f in src/*.py; do ruff check "$f"; done` reaches
  `src/*.py`); a word with a substitution, or a variable whose value word splitting would split, leaves it UNKNOWN
  (#945).
- A setting behind an environment guard (Ruby `if ENV["COVERAGE"]`) counts only where the command's environment meets
  it, read like the shell tests above, with the variables each CI provider documents in every job (`CI=true`);
  unsettled is UNKNOWN. Cargo's `[workspace.lints]` counts only in crates that set `lints.workspace = true` (#589).
- A setting behind a CMake `option()` counts where a CI configure sets the option so, else by the option's default
  (#588). Where it holds in no CI build the setting is absent, and the result names it, where it is and the
  definition that would build it (`-DENABLE_ADDRESS_SANITIZER=ON`) (#772).
