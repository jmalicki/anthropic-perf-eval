"""Choice instances: sites with alternative encodings, and static timing over them.

Instance format (ported from the PPD study, ``study/joint-count-bounds`` 3e0c6b5c,
``scripts/ppd/l4_stage2.py`` docstring):

- ``resources``: slots per cycle for ``alu``, ``valu``, ``load``, ``store``, ``flow``.
- ``scratch_words`` (default 1536) and ``horizon`` (issue cycles are in ``[0, horizon - 1]``).
- ``inputs``: ``{name: {ready, words, addr?}}``: values live at the start; a reader issues at
  ``>= ready``.
- ``setup``: ``{name: {engine, words, release, external_readers}}``: a shared op that is present
  iff some chosen alternative reads it (or always, with external readers).
- ``sites``: each has an ``id``, a ``cohort_key``, ``alts`` (``{enc: {ops: [...], out: op id}}``;
  an op has ``id``, ``engine``, ``preds``, optional ``release``, ``shiftable``, ``words``) and
  ``readers`` of the site's output (common to every alternative; optional ``deadline``).
- ``background`` (optional): fixed engine usage per cycle and fixed scratch blocks.

Every edge has latency 1: a consumer issues at least one cycle after its producer. The objective is
the makespan, 1 + the last issue cycle of any op (background excluded).
"""
from __future__ import annotations

import collections
import hashlib
import json
from pathlib import Path

VEC = 8
INSTANCE_DIR = Path(__file__).resolve().parent / "instances"


def load(path) -> dict:
    """Load an instance and record the sha256 of its bytes (every result names the instance)."""
    raw = Path(path).read_bytes()
    inst = json.loads(raw)
    inst["_sha256"] = hashlib.sha256(raw).hexdigest()
    return inst


def ckey(k) -> str:
    """Normalised cohort key (dict keys and JSON strings compare equal)."""
    if isinstance(k, dict):
        return json.dumps(k, sort_keys=True)
    if isinstance(k, str) and k.startswith("{"):
        return json.dumps(json.loads(k), sort_keys=True)
    return str(k)


def site_id(site) -> str:
    return str(site["id"])


def alt_timing(inst, site, alt):
    """Static head and tail of every op of one alternative (unit latency, capacity ignored).

    head(op): earliest issue cycle from releases, input ready times, setup release + 1 and chain
    predecessors + 1. tail(op): cycles that must follow op's issue (chain successors, and 1 for the
    output when the site has readers).
    """
    inputs, setup = inst.get("inputs", {}), inst.get("setup", {})
    ops = {o["id"]: o for o in alt["ops"]}
    head: dict = {}

    def h(oid):
        if oid not in head:
            o = ops[oid]
            v = o.get("release", 0)
            for p in o.get("preds", []):
                if p in ops:
                    v = max(v, h(p) + 1)
                elif p in setup:
                    v = max(v, setup[p].get("release", 0) + 1)
                elif p in inputs:
                    v = max(v, inputs[p].get("ready", 0))
                else:
                    raise KeyError(f"{site_id(site)}: unknown pred {p}")
            head[oid] = v
        return head[oid]

    for oid in ops:
        h(oid)
    succ = collections.defaultdict(list)
    for o in alt["ops"]:
        for p in o.get("preds", []):
            if p in ops:
                succ[p].append(o["id"])
    tail: dict = {}

    def t(oid):
        if oid not in tail:
            v = max((1 + t(s) for s in succ[oid]), default=0)
            if oid == alt["out"] and site.get("readers"):
                v = max(v, 1)
            tail[oid] = v
        return tail[oid]

    for oid in ops:
        t(oid)
    return head, tail
