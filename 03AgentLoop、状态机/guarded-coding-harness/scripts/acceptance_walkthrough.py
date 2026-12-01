#!/usr/bin/env python
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend_lab.lab import LabError
from backend_lab.walkthrough import (
    format_step,
    run_next_step,
    start_walkthrough,
    walkthrough_status,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Step-by-step real-operation acceptance walkthrough"
    )
    parser.add_argument(
        "--lab-root",
        type=Path,
        default=Path(os.getenv("HARNESS_WALKTHROUGH_ROOT", "/tmp/guarded-harness-walkthrough")),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("start", help="Start or restart walkthrough progress")
    subparsers.add_parser("next", help="Run and explain the next acceptance step")
    subparsers.add_parser("status", help="Show completed and pending steps")
    args = parser.parse_args()

    try:
        if args.command == "start":
            print(json.dumps(start_walkthrough(args.lab_root), ensure_ascii=False, indent=2))
        elif args.command == "next":
            print(format_step(run_next_step(args.lab_root)))
        elif args.command == "status":
            print(
                json.dumps(
                    walkthrough_status(args.lab_root),
                    ensure_ascii=False,
                    indent=2,
                )
            )
    except LabError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
