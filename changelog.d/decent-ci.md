- **decent_ci is recognised as CI**
  ([#719](https://github.com/found-empty/emptyproof/issues/719)): its files at the repository's root
  (`.decent_ci.yaml`, `.decent_ci-<OS>.yaml`) were read as plain YAML. It is set up outside the repository, so
  `ci-current` asks for evidence that it runs and names files left years behind the CI that does.
