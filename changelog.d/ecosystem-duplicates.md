- **Shared ecosystem helpers:** settings lines, Python settings files, programs not built, build-output folders, Cargo
  settings files and crates, INI booleans, Python's and coverage.py's script runs, JS dependency fields, YAML-or-JSON
  documents and image-build commands each have one definition. Folding them fixed drifted copies: mypy's
  `ignore_errors = 1` (or `yes`, `on`) counts, `coverage run --debug trace -m pytest` runs pytest, a member crate
  under the root's `src/` is its own crate, `docker compose build` reads the Dockerfiles its services build, and a
  Data Package's `licenses: 5` no longer stops the run
  ([#913](https://github.com/found-empty/emptyproof/issues/913)).
