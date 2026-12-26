- **CMake directory variables:** a source, included file or subdirectory named through one
  (`${CMAKE_CURRENT_SOURCE_DIR}/a.cpp`, `${PROJECT_SOURCE_DIR}/tst/a.c`) in a subdirectory's `CMakeLists.txt` is read
  from the project's root, as CMake reads it, not from that subdirectory a second time
  ([#784](https://github.com/found-empty/emptyproof/issues/784)).
