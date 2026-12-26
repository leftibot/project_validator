- **C and C++ dependency audits:** `dependency-audit` is asked of C and C++ where Conan declares dependencies, passed
  by osv-scanner or `trivy fs` reading a committed `conan.lock`; dependencies only CPM, FetchContent, vcpkg or Meson
  wraps declare skip, saying no known auditor reads them ([#734](https://github.com/found-empty/emptyproof/issues/734)).
