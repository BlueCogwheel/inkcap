"""Module entrypoint for `python -m inkcap`."""

from __future__ import annotations

import sys

from inkcap.cli import main

if __name__ == "__main__":
    sys.exit(main())
