"""Module entrypoint for ``python -m slot_mcp``."""

from __future__ import annotations

import sys

from slot_mcp.cli import main

if __name__ == "__main__":
    sys.exit(main())
