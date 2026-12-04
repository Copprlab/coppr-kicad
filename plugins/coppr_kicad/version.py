"""Package metadata and shared constants for Coppr for KiCad."""
from __future__ import annotations

__version__ = "1.0.0"

PLUGIN_ID = "com.copprlab.kicad"
PLUGIN_NAME = "Coppr for KiCad"
PLUGIN_CATEGORY = "Parts & Verification"
PLUGIN_DESCRIPTION = (
    "Pull verified parts from Coppr Cloud, parse datasheets with 481 checks, "
    "and run Pre-Fab Triage"
)

DEFAULT_API_URL = "https://api.copprlab.com"
CONSOLE_URL = "https://copprlab.com/console"
WEBSITE_URL = "https://copprlab.com"
DEFAULT_LIB_NAME = "coppr"
MAX_PDF_BYTES = 40 * 1024 * 1024
