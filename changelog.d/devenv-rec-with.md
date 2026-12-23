- **devenv hooks in a `rec { }` set or after `with pkgs;`:** they are read; hooks set in a way that is not read
  (`lib.mkIf ci { … }`) are unknown rather than none ([#814](https://github.com/found-empty/emptyproof/issues/814)).
