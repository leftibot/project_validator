- **A later step that fails the job on a step's outcome:** a `continue-on-error` step is still a gate when the
  step that fails the job prints before `exit 1`, or its `if:` names several steps joined by `||`. Steps joined by
  `&&` are not rechecked: the job fails only when all of them failed
  ([#783](https://github.com/found-empty/emptyproof/issues/783)).
