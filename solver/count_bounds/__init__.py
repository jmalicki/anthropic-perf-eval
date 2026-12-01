"""Certified count bounds for choice instances, folded into an exact Stage 2 (off by default).

``python -m solver.count_bounds bounds INSTANCE.json`` derives a feasible cutoff U from the
instance, proves count and site bounds over a relaxation at ``makespan <= U``, and prints the
certificate; ``solve`` builds the exact Stage 2 with only the proved restrictions folded in. See
``docs/research/count_bounds.md`` and the module docstrings of ``bounds``, ``stage1``, ``stage2``.
"""
