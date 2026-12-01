from __future__ import annotations

import argparse
from pathlib import Path

from guarded_harness.revalidation import run_revalidation


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True)
    args = parser.parse_args()
    run_revalidation(Path(args.request))


if __name__ == "__main__":
    main()
