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
  an op has ``id``, ``engine``, ``preds``, optional ``release``, ``shiftable``, ``words``;
  ``shiftable`` is allowed only on ``valu`` ops: such an op takes 1 VALU slot or 8 ALU slots) and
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
    check_format(inst)
    return inst


# Keys each level of the format may carry (interface v1). Anything else is rejected: a field the
# models silently dropped would leave validate and Stage 2 looser than the producer's real problem.
# "Informational" keys are never read by any model (provenance, producer-private `ext`, etc.).
KEYS = {
    "instance": {"name", "resources", "scratch_words", "horizon", "inputs", "setup", "sites", "background",
                 "_sha256", "_source_schedule",  # in-memory annotations (digest; the harness's source placement)
                 # informational
                 "provenance", "schema", "producer", "objective", "scope", "ext"},
    "site": {"id", "cohort_key", "alts", "readers", "baseline",
             # informational ("eligible" must equal the alternatives)
             "eligible", "group", "kind", "ext"},
    "alt": {"ops", "out", "ext"},
    "op": {"id", "engine", "preds", "release", "shiftable", "words"},
    "reader": {"id", "engine", "deadline", "release", "words"},
    "setup": {"engine", "words", "release", "external_readers"},
    "input": {"ready", "words", "addr"},
    "background": {"usage", "scratch_blocks"},
    "resources": {"alu", "valu", "load", "store", "flow"},
}
ENGINES = {"alu", "valu", "load", "store", "flow"}


def _keys(level, d, where):
    bad = sorted(set(d) - KEYS[level])
    if bad:
        raise ValueError(f"{where}: unknown {level} key(s) {bad} (interface v1 whitelist; see "
                         "docs/research/count_bounds_interface.md, refused-in-v1 list)")


def check_format(inst):
    """Reject what the three models (Stage 1, Stage 2, validate) would read differently, and every key
    outside the v1 whitelist, at every level."""
    _keys("instance", inst, "instance")
    _keys("resources", inst["resources"], "resources")
    _keys("background", inst.get("background", {}), "background")
    if inst.get("objective") not in (None,) and (inst["objective"] or {}).get("kind", "makespan") != "makespan":
        raise ValueError("only the makespan objective is modelled")
    for name, d in inst.get("inputs", {}).items():
        _keys("input", d, f"input {name}")
    for name, d in inst.get("setup", {}).items():
        _keys("setup", d, f"setup {name}")
        if d["engine"] not in ENGINES:
            raise ValueError(f"setup {name}: engine {d['engine']}")
    for site in inst["sites"]:
        _keys("site", site, f"site {site.get('id')}")
        if "eligible" in site and sorted(site["eligible"]) != sorted(site["alts"]):
            raise ValueError(f"site {site['id']}: eligible {site['eligible']} differs from its alternatives")
        if "baseline" in site and site["baseline"] not in site["alts"]:
            raise ValueError(f"site {site['id']}: baseline {site['baseline']} is not an alternative")
        for a, alt in site["alts"].items():
            _keys("alt", alt, f"site {site['id']}.{a}")
            for o in alt["ops"]:
                _keys("op", o, f"site {site['id']}.{a}.{o.get('id')}")
                if o["engine"] not in ENGINES:
                    raise ValueError(f"site {site['id']}.{a}.{o['id']}: engine {o['engine']} (alternative ops need a slot engine)")
                if o.get("shiftable") and o["engine"] != "valu":
                    raise ValueError(f"site {site['id']}.{a}.{o['id']}: shiftable is only defined for valu ops "
                                     f"(engine {o['engine']})")
            if alt["out"] not in {o["id"] for o in alt["ops"]}:
                raise ValueError(f"site {site['id']}.{a}: out {alt['out']} is not one of its ops")
        for r in site.get("readers", []):
            _keys("reader", r, f"site {site['id']} reader {r.get('id')}")
            if r["engine"] not in ENGINES | {"none"}:
                raise ValueError(f"site {site['id']} reader {r['id']}: engine {r['engine']}")


def ckey(k) -> str:
    """Normalised cohort key (dict keys and JSON strings compare equal)."""
    if isinstance(k, dict):
        return json.dumps(k, sort_keys=True)
    if isinstance(k, str) and k.startswith("{"):
        return json.dumps(json.loads(k), sort_keys=True)
    return str(k)


def site_id(site) -> str:
    return str(site["id"])


SITE_PRED = "site:"


def site_pred(p):
    """``"site:<id>"`` names the output of another site's chosen alternative; else None."""
    return p[len(SITE_PRED):] if isinstance(p, str) and p.startswith(SITE_PRED) else None


def site_order(inst):
    """Site ids in dependency order (a site after every site it reads). Raises on a cycle."""
    sites = {site_id(s): s for s in inst["sites"]}
    deps = {sid: {site_pred(p) for alt in s["alts"].values() for o in alt["ops"] for p in o.get("preds", [])
                  if site_pred(p)} for sid, s in sites.items()}
    order, done = [], set()
    while len(order) < len(sites):
        ready = [sid for sid in sites if sid not in done and deps[sid] <= done]
        if not ready:
            raise ValueError("cross-site preds form a cycle")
        order += ready
        done |= set(ready)
    return order


def timing(inst):
    """``{(site, enc): (head, tail)}`` for every alternative (unit latency, capacity ignored).

    head(op): earliest issue from releases, input ready times, setup release + 1, chain predecessors
    + 1, and for a cross-site pred the EARLIEST output head over that site's alternatives + 1.
    tail(op): cycles that must follow op's issue: chain successors, 1 for the output when the site has
    readers, and for an output read by other sites the SMALLEST tail any alternative of the reading
    site imposes (0 for an alternative that does not read it). Both are lower bounds whatever the
    other sites choose.
    """
    inputs, setup = inst.get("inputs", {}), inst.get("setup", {})
    sites = {site_id(s): s for s in inst["sites"]}
    order = site_order(inst)
    out_head, res = {}, {}
    heads = {}
    for sid in order:
        site = sites[sid]
        for a, alt in site["alts"].items():
            ops = {o["id"]: o for o in alt["ops"]}
            head: dict = {}

            def h(oid):
                if oid not in head:
                    o = ops[oid]
                    v = o.get("release", 0)
                    for p in o.get("preds", []):
                        if site_pred(p):
                            v = max(v, out_head[site_pred(p)] + 1)
                        elif p in ops:
                            v = max(v, h(p) + 1)
                        elif p in setup:
                            v = max(v, setup[p].get("release", 0) + 1)
                        elif p in inputs:
                            v = max(v, inputs[p].get("ready", 0))
                        else:
                            raise KeyError(f"{sid}: unknown pred {p}")
                    head[oid] = v
                return head[oid]

            for oid in ops:
                h(oid)
            heads[sid, a] = head
        out_head[sid] = min(heads[sid, a][alt["out"]] for a, alt in site["alts"].items())
    out_tail = {}
    for sid in reversed(order):
        site = sites[sid]
        for a, alt in site["alts"].items():
            ops = {o["id"]: o for o in alt["ops"]}
            succ = collections.defaultdict(list)
            for o in alt["ops"]:
                for p in o.get("preds", []):
                    if p in ops:
                        succ[p].append(o["id"])
            tail: dict = {}

            def t(oid):
                if oid not in tail:
                    v = max((1 + t(x) for x in succ[oid]), default=0)
                    if oid == alt["out"]:
                        if site.get("readers"):
                            v = max(v, 1)
                        v = max(v, out_tail.get(sid, 0))
                    tail[oid] = v
                return tail[oid]

            for oid in ops:
                t(oid)
            res[sid, a] = (heads[sid, a], tail)
        # this site's alternatives constrain the outputs it reads
        for src in {site_pred(p) for alt in site["alts"].values() for o in alt["ops"]
                    for p in o.get("preds", []) if site_pred(p)}:
            imposed = min(max((1 + res[sid, a][1][o["id"]] for o in alt["ops"]
                               if SITE_PRED + src in o.get("preds", [])), default=0)
                          for a, alt in site["alts"].items())
            out_tail[src] = max(out_tail.get(src, 0), imposed)
    return res


def alt_timing(inst, site, alt):
    """Head and tail of every op of one alternative (see ``timing``)."""
    sid = site_id(site)
    a = next(k for k, v in site["alts"].items() if v is alt)
    return timing(inst)[sid, a]
