- **`lint & pid=$!; wait "$pid" || true`:** a `wait` whose fallback hides its status (`|| true`, `|| echo`) no longer
  lets the background job fail CI; `|| exit 1` still does ([#822](https://github.com/found-empty/emptyproof/issues/822)).
