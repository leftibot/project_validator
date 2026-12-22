- **`just -d /tmp/x test` no longer hangs:** just told to work outside the project is not followed, as `cd /tmp && just`
  already was ([#957](https://github.com/found-empty/emptyproof/issues/957)).
