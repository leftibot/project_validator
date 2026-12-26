- **JVM compiler-warnings by the rules' core:** Java's core is bare `-Xlint` (alone it warns; `-Xlint:all` is the
  rest); Scala's core gains `-unchecked`; Kotlin's is a CI build keeping kotlinc's defaults (no `suppressWarnings`,
  `-nowarn` or `<nowarn>`), whatever spells its plugin
  ([#871](https://github.com/found-empty/emptyproof/issues/871)).
