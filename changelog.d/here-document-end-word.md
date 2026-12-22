- **An indented `EOF` inside a here-document:** only the end word alone on its line ends the body, after leading tabs
  for `<<-`, as in bash; the lines after an indented one are no longer read as commands
  ([#826](https://github.com/found-empty/emptyproof/issues/826)).
