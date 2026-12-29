"""C++, judged on its own C++ flags (`CMAKE_CXX_FLAGS`, `cpp_std`), never C's, and Objective-C++ on its own; shared code
is in `c_family`."""

from __future__ import annotations

from emptyproof.ecosystems.c import CXX_SOURCES, CXX_TEMPLATES, c_family_ecosystem

CXX = c_family_ecosystem(
    "C++",
    "https://isocpp.org/",
    CXX_SOURCES,
    ("Objective-C++", "https://en.wikipedia.org/wiki/Objective-C#Objective-C++"),
    CXX_TEMPLATES,
)
