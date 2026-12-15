"""Command line: ``python -m mock_systems.pdfgen --out DIRECTORY``."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from mock_systems.pdfgen import write_all


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mock_systems.pdfgen",
        description="Render the synthetic document catalogue as PDF files.",
    )
    parser.add_argument("--out", type=Path, required=True, help="output directory")
    args = parser.parse_args(argv)
    count = write_all(args.out)
    sys.stdout.write(f"Wrote {count} PDF files to {args.out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
