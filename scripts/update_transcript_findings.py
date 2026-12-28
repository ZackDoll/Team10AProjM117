"""Update the transcript findings report once, or watch for changes."""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from m117.findings import REPORT, TRANSCRIPTS, refresh, snapshot  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true", help="check every two seconds until interrupted")
    args = parser.parse_args()
    previous = None
    while True:
        try:
            current = snapshot(TRANSCRIPTS)
            if current != previous:
                if refresh(TRANSCRIPTS, REPORT):
                    print(f"Updated {REPORT}", flush=True)
                previous = current
        except (OSError, ValueError) as exc:
            if not args.watch:
                parser.exit(1, f"{exc}\n")
            print(f"Could not refresh transcript findings: {exc}", file=sys.stderr)
        if not args.watch:
            return
        time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
