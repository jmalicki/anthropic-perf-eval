"""Registry of choice producers under acceptance.

Add a producer for a new family of choice sites (lane A/B encodings, startup constants, pause
placement) by returning a ``Producer`` whose ``instance()`` builds the choice instance (a JSON file
under ``solver/count_bounds/instances/`` or a ``from_ssa`` window) and, once a per-site materialiser
exists, a ``materialise(inst, encoding, schedule) -> (kernel_json, scheduler_json)``.
"""
from __future__ import annotations

import pytest

from solver.count_bounds.acceptance import Producer
from solver.count_bounds.instance import INSTANCE_DIR, load


def json_producer(name, **kw):
    return Producer(name, lambda: load(INSTANCE_DIR / f"{name}.json"), **kw)


SHALLOW = [json_producer(n) for n in ("synth_open", "synth_quota", "adv_correlated", "adv_setup_cohort",
                                      "adv_tie_at_U")]
DEEP = [json_producer("iso4", uppers=("greedy",), note="81 assignments, horizon 89")]


def dir_producers(path):
    """One Producer per instance JSON in a directory (e.g. lane A's `acceptance_cut --out-dir`).

    Skips ``index.json`` and ``*.source.json`` / ``*.oracle_optima.json`` files."""
    from pathlib import Path
    out = []
    for f in sorted(Path(path).glob("*.json")):
        if f.name == "index.json" or f.name.endswith((".source.json", ".oracle_optima.json")):
            continue
        out.append(Producer(f.stem, lambda f=f: load(f)))
    return out


def env_producers(var):
    """Producers from the directory named by environment variable ``var`` (none if unset)."""
    import os
    path = os.environ.get(var)
    return dir_producers(path) if path else []
