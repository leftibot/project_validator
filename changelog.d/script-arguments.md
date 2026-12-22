- **A package script gets the arguments its package manager gives it**
  ([#736](https://github.com/found-empty/emptyproof/issues/736)): `npm run test -- --coverage` was read
  as the script alone, so its coverage run was not seen. npm passes the positional words and what follows `--`;
  yarn, pnpm and bun the words after the script's name. `pre` and `post` scripts get none.
