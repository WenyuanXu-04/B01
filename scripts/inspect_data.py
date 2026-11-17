"""Inspect immutable B01 releases using the repository's src package."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from b01.data.validation import main

if __name__ == "__main__":
    raise SystemExit(main())
