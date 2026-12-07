"""Find finite families of addresses between two lane-wise packet gathers in SSA."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from solver.count_bounds.affine_gather_sources import (
    MASK,
    Affine,
    Index,
    OutsideGrammar,
    check_shape,
    destination,
    families,
    main,
    register,
)

__all__ = ["MASK", "Affine", "Index", "OutsideGrammar", "check_shape", "destination", "families", "register"]

if __name__ == "__main__":
    main()
