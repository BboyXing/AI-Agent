from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.evidence_support import create_fixture_workspace


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create an isolated Git repository with one failing test for manual harness testing."
    )
    parser.add_argument(
        "path",
        type=Path,
        help="New or empty directory for the demo workspace.",
    )
    args = parser.parse_args()

    target = args.path.resolve()
    if target.exists() and any(target.iterdir()):
        parser.error(f"Target directory is not empty: {target}")
    create_fixture_workspace(target)
    print(target)
    print()
    print("Initial verification:")
    print(f"  cd {target}")
    print(f"  {shlex.quote(sys.executable)} -m pytest -q -p no:asyncio")
    print()
    print("Use in .env:")
    print(f"  GUARDED_WORKSPACE={target}")


if __name__ == "__main__":
    main()
