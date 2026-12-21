- **A formatter checks the data files its run reaches:** `data-wellformed` counted a run of `prettier --check` or
  `biome check` for every JSON and YAML file, also those its settings or arguments leave out. A run now counts for
  the files it reaches, as for code: the others are "parse today, but nothing in CI checks them", and unknown where
  what the run reaches is not known
  ([#749](https://github.com/found-empty/emptyproof/issues/749)).
