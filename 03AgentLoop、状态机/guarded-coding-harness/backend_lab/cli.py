from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .lab import SCENARIO_INFO, LabError, inspect_scenario, run_scenario
from .resilience import RESILIENCE_SCENARIOS, run_resilience_scenario


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Interactive backend lab for the guarded harness"
    )
    result.add_argument(
        "--lab-root",
        type=Path,
        default=Path(os.getenv("HARNESS_LAB_ROOT", "/tmp/guarded-harness-lab")),
    )
    subparsers = result.add_subparsers(dest="command", required=True)

    subparsers.add_parser("list", help="List all lab scenarios and variants")
    explain = subparsers.add_parser("explain", help="Explain one scenario")
    explain.add_argument("scenario")

    run = subparsers.add_parser("run", help="Run one scenario variant")
    run.add_argument("scenario")
    run.add_argument("variant")

    inspect = subparsers.add_parser("inspect", help="Compare saved variants")
    inspect.add_argument("scenario")

    resilience = subparsers.add_parser(
        "resilience",
        help="Run one resilience and recovery scenario",
    )
    resilience.add_argument("scenario", choices=RESILIENCE_SCENARIOS)
    return result


def main() -> None:
    args = parser().parse_args()
    try:
        if args.command == "list":
            for scenario, info in SCENARIO_INFO.items():
                print(f"{scenario}\t{info['title']}\tvariants={','.join(info['variants'])}")
            return
        if args.command == "explain":
            info = SCENARIO_INFO.get(args.scenario)
            if info is None:
                raise LabError(f"Unknown scenario: {args.scenario}")
            print(json.dumps({"scenario": args.scenario, **info}, ensure_ascii=False, indent=2))
            return
        if args.command == "run":
            payload = run_scenario(args.lab_root, args.scenario, args.variant)
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            return
        if args.command == "inspect":
            print(inspect_scenario(args.lab_root, args.scenario))
            return
        if args.command == "resilience":
            payload = run_resilience_scenario(args.lab_root, args.scenario)
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            return
    except LabError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
