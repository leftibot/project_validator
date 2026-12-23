"""Kinds of Meson project, for tests that run a check in every layout: Meson build files and nothing else."""

from __future__ import annotations

from tests.layouts.model import ProjectLayout

LAYOUTS = (
    ProjectLayout(
        name="Meson build files",
        files={
            "meson.build": "project('shop')\nsubdir('data')\n",
            "data/meson.build": "install_data('prices.txt')\n",
            "meson.options": "option('prices', type: 'boolean', value: true)\n",
        },
        languages=frozenset(),
        build_systems=frozenset({"Meson"}),
        formats=frozenset({"Meson"}),
    ),
)
