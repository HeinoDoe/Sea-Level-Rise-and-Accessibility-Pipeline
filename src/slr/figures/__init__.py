"""Figures and tables of the thesis. One file per figure or table.

Each file reads the model results and writes to outputs/figures/ or outputs/tables/. So the
numbers in the thesis always match the results.
"""

from __future__ import annotations

import importlib
import pkgutil


def build_all() -> None:
    """Create all figures that only need the model results.

    Figures with screenshots of the atlas have no ``build`` and are created separately.
    """
    for mod in pkgutil.iter_modules(__path__):
        if mod.name.startswith("fig_"):
            module = importlib.import_module(f"{__name__}.{mod.name}")
            if hasattr(module, "build"):
                module.build()
