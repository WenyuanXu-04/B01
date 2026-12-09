"""Command line for the initial B-board container (@req REQ-23)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .pipeline import DEFAULT_BUDGET_SECONDS, run


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=Path("/input"))
    parser.add_argument("--output-dir", type=Path, default=Path("/output"))
    parser.add_argument("--facts-only", action="store_true", help="run without a model gateway")
    parser.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS,
                        help="total wall-clock budget in seconds (default: %(default)s)")
    args = parser.parse_args(argv)
    print(json.dumps(run(args.input_dir, args.output_dir, use_model=not args.facts_only,
                         budget_seconds=args.budget_seconds),
                     ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
