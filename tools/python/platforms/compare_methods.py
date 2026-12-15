"""Convenience entrypoint for running the deterministic Method 1 vs. Method 2 comparison on GitHub.

Delegates to `compare_multi_platforms.main(["--platforms", "github", ...])` so both single-platform
and multi-platform comparisons share one self-contained evaluator with no external repo imports.
"""

from __future__ import annotations

import sys
from pathlib import Path

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from compare_multi_platforms import main as run_comparison


def main(argv: list[str] | None = None) -> int:
    extra = list(argv if argv is not None else sys.argv[1:])
    if "--platforms" not in extra:
        extra = ["--platforms", "github", *extra]
    return run_comparison(extra)


if __name__ == "__main__":
    raise SystemExit(main())
