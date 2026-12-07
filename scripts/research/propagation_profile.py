"""Repository entry point for the standalone CP-SAT Lab profiler."""

from pathlib import Path
import sys

if __package__ in (None, ""):
    # Keep direct invocation of this historical script working in a source checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from packages.cpsat_lab.cpsat_lab.cli import main
from packages.cpsat_lab.cpsat_lab.domains import compare_domains as compare

__all__ = ["compare", "main"]

if __name__ == "__main__":
    main()
