- **`env -S` shebangs** ([#909](https://github.com/found-empty/emptyproof/issues/909)): in
  `#!/usr/bin/env -S bash -euo pipefail`, the shell's flags are read, not env's `-S`; env's options with a value
  (`-u NAME`, `--chdir=DIR`) and `--split-string=` no longer hide the program.
