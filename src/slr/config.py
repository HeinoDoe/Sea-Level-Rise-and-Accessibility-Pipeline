"""Reads the settings from the folder config/. All numbers of the model are set there."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

# The project folder (two levels above src/slr/).
ROOT = Path(__file__).resolve().parents[2]


@lru_cache
def load(name: str) -> dict:
    """Read one settings file, e.g. ``load("prototype")`` reads config/prototype.yml.

    The file is read only once and then kept in memory.
    """
    with open(ROOT / "config" / f"{name}.yml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def analysis_crs() -> str:
    """The coordinate system of all calculations: EPSG:25832 (ETRS89 / UTM zone 32N, metres)."""
    return load("paths")["crs"]["analysis"]
