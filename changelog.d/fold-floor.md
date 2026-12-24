- **A format with no product lines beside one with lines** ([#959](https://github.com/found-empty/emptyproof/issues/959)):
  `data-wellformed` raised a ValueError when the repository file was the only TOML file and another format passed.
  Languages folded into one result now weigh at least the score's floor, as the score weighs sizes. Score version 24:
  a slot with a language under the floor among its lines scores differently.
