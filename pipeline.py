#!/usr/bin/env python3
"""Launcher: `python pipeline.py --help`. Adds src/ to the path; no install step needed."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from crm_etl.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
