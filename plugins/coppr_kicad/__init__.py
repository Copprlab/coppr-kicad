"""Coppr for KiCad core package (KiCad 8/9/10 SWIG + KiCad 11+ IPC API)."""
from __future__ import annotations

from .backend import KiCadBackend, SwigBackend, create_backend
from .ipc_bridge import IpcBackend
from .version import (
    CONSOLE_URL,
    DEFAULT_API_URL,
    DEFAULT_LIB_NAME,
    PLUGIN_ID,
    PLUGIN_NAME,
    WEBSITE_URL,
    __version__,
)

__all__ = [
    "__version__",
    "CONSOLE_URL",
    "DEFAULT_API_URL",
    "DEFAULT_LIB_NAME",
    "PLUGIN_ID",
    "PLUGIN_NAME",
    "WEBSITE_URL",
    "KiCadBackend",
    "SwigBackend",
    "IpcBackend",
    "create_backend",
]
