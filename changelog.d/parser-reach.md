- **Parsers of data files:** `data-wellformed` counts a parser's run (`yamllint`, `jq`, `check-jsonschema`, the
  `check-json` hook) for the files it names, not for every file of its format; one naming only files outside the
  checkout counts for none. Validators of data (`ajv`, `frictionless`, `ansible-lint`, Redocly), prettier's XML
  plugin, and the build files of dart, buf, helm and NuGet now count too
  ([#759](https://github.com/cpp-best-practices/project_validator/issues/759)).
