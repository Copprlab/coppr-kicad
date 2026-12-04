"""KiCad PCM plugin entry point for Coppr for KiCad (com.copprlab.kicad).

Uses strictly relative imports so it loads identically whether installed via
KiCad Plugin and Content Manager (`com_copprlab_kicad`), copied into a user
scripting plugins folder, or imported directly from this repository.
"""
from __future__ import annotations

from .coppr_kicad.plugin import CopprKiCadPlugin, register_plugin

__all__ = ["CopprKiCadPlugin", "register_plugin"]

# Automatically register with KiCad when imported inside pcbnew.
_REGISTERED_PLUGIN = register_plugin()
