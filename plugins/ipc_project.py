"""KiCad 11+ IPC entrypoint for Project Manager scope."""
from __future__ import annotations

import sys
from pathlib import Path

if __package__:
    from .coppr_kicad.backend import SCOPE_PROJECT
    from .coppr_kicad.ipc_entry import run_ipc_action
else:
    _PLUGINS_DIR = str(Path(__file__).resolve().parent)
    if _PLUGINS_DIR not in sys.path:
        sys.path.insert(0, _PLUGINS_DIR)
    from coppr_kicad.backend import SCOPE_PROJECT  # type: ignore[no-redef]
    from coppr_kicad.ipc_entry import run_ipc_action  # type: ignore[no-redef]


def main() -> int:
    return run_ipc_action(scope=SCOPE_PROJECT)


if __name__ == "__main__":
    raise SystemExit(main())
