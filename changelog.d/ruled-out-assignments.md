- **`T=all; if [ -n "$X" ]; then T=check; fi; make $T`:** where the job leaves `X` unset, the branch sets nothing
  either, so only `make all` runs; in a container `X` may be set and both do
  ([#823](https://github.com/found-empty/emptyproof/issues/823)).
