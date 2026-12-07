"""Cut a choice instance from the compiler's own output: a window of a scheduler output JSON.

Input: the JSON of ``generate_ssa_kernel.py --output-json`` (``ssa_ops`` with cycles and
``dep_ids``, lowered ``ops`` with the chosen encodings) and a window ``[t0, t1)`` of source cycles.

- Every SSA op issued in the window becomes a site. The matcher gives the choice sites their
  alternatives from the op itself: ``select_choice`` -> ``vselect`` (one FLOW op) or ``fma``
  (``select_fma_vector_ops`` VALU ops: a multiply_add, after a subtract when there are two);
  ``const_choice`` -> ``load`` (one LOAD op) or ``add_imm`` (one FLOW op). Every other op is a
  single-alternative site with its own engine; VALU ops with a shiftable opcode (the set in
  ``scripts/static_bounds.py``) may take 8 ALU slots when the run allowed shifts.
- A window op reading an op issued before t0 reads an input ready at (source cycle + 1 - t0).
- A window op read by an op issued at or after t1 gets a zero-slot reader with deadline = that
  consumer's source cycle - t0: the consumer stays where the source put it.
- Background: every lowered slot of the source at local cycles ``[0, horizon)`` that does not belong
  to a window op. The horizon covers every window op and every deadline.

The source placement of the window, with first-fit addresses for the window's values, is then
checked with ``validate`` on the cut instance; the cut is refused if it does not validate (the PPD
instance-cut defect: a cut that excludes its own source schedule). Its local makespan is a feasible
cutoff U for this instance and nothing else.

SCOPED. The instance is a model of the window, not of the kernel: scratch holds only the window's
values (values live across the window are not modelled); ConstChoice's ALU-derived alternative is
offered only when requested. A window is refused if a later ALU-derived constant may read a
window value (its conditional boundary dependency is not modelled); address reuse can cause
conservative refusals. A window with split shifts, eliminated
broadcasts, memory edges or non-slot engines is refused. The objective is the window's local
makespan with the later consumers' deadlines.
"""

from __future__ import annotations

import collections
import hashlib
import json

from scripts.inspect_schedule import SHIFT_LANE_FACTOR
from scripts.static_bounds import SHIFTABLE_OPCODES

from . import const_forms
from .instance import SITE_PRED, VEC
from .validate import required, validate

ENGINES = ("alu", "valu", "load", "store", "flow")
CAPS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
CHOICES = ("select_choice", "const_choice")


class CutRefused(ValueError):
    """The window cannot be cut soundly (reason in the message); nothing is derived from it."""


def _refuse_external_alu_reads(d, ssa, win, t1):
    """Refuse a pinned window if a later lowered constant may read one of its words.

    Conditional ALU operands are absent from SSA dep_ids. Address reuse can make this
    conservative: a matching word might hold a different value by the later cycle.
    """
    later = [
        o for o in d["ops"] if o.get("from_const_choice") is not None and o.get("engine") == "alu" and o["cycle"] >= t1
    ]
    if not later:
        return
    try:
        addresses = d["vreg_to_addr"]
        words = set()
        for i in win:
            dest = ssa[i].get("dest")
            if dest:
                base = addresses[const_forms._vreg_key(dest)]
                words.update(range(base, base + _words(ssa[i])))
        for op in later:
            _, _, left, right = op["slot"]
            if int(left) in words or int(right) in words:
                raise CutRefused(
                    "later ALU-derived constant may read a window value; "
                    "its conditional boundary dependency is not modelled"
                )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, CutRefused):
            raise
        raise CutRefused("cannot check later ALU-derived constant boundary operands") from exc


def _words(op):
    dest = op.get("dest") or ""
    return (VEC if dest.endswith("_v") else 1) if dest else 0


FORCED_SELECT = {"fma": "fma", "vselect": "vselect"}
FORCED_CONST = {"load": "load", "add_imm": "add_imm"}


def _alternatives(op, shift_on, opts, target, forms=("load", "add_imm")):
    """``{enc: alternative}`` for one SSA op (choice sites from the matcher, others singletons).

    A choice the run forces (``--select-choice``/``--const-choice``) keeps only the forced form,
    as the scheduler's model does. ``target="scheduler"`` (a Stage 1 for the scheduler's own CP-SAT)
    refuses a free ConstChoice: that model also offers an ALU-derived form, which is not described
    here, and leaving an alternative out would make Stage 1 stop being a relaxation."""
    preds = [SITE_PRED + "?"]  # placeholder, replaced by the caller
    opc, eng = op["opcode"], op["engine"]
    if opc == "select_choice" and opts.get("select_choice") == "vselect":
        return {"vselect": {"ops": [{"id": "op", "engine": "flow", "preds": preds}], "out": "op"}}
    alts = _choice_alternatives(op, preds)
    if alts is not None:
        mode = opts.get("select_choice" if opc == "select_choice" else "const_choice", "optimize")
        forced = (FORCED_SELECT if opc == "select_choice" else FORCED_CONST).get(mode)
        if forced is not None:
            return {forced: alts[forced]}
        if opc == "const_choice" and target == "scheduler" and "alu" not in forms:
            raise CutRefused(
                f"const {op['id']}: a free ConstChoice has an ALU-derived form in the scheduler's model "
                "that Stage 1 does not describe; fix --const-choice load|add_imm, or offer --const-forms load,add_imm,alu"
            )
        return alts
    if eng not in ENGINES:
        raise CutRefused(f"op {op['id']}: engine {eng} has no slot model")
    o = {"id": "op", "engine": eng, "preds": preds}
    if shift_on and eng == "valu" and opc in SHIFTABLE_OPCODES:
        o["shiftable"] = True
    return {eng: {"ops": [o], "out": "op"}}


def _choice_alternatives(op, preds):
    opc = op["opcode"]
    if opc == "select_choice":
        if op.get("select_fma_vector_ops") != 1:
            # the FMA path's SUB may be shared by a CSE group; charging it per site would make Stage 1
            # stricter than the scheduler's model
            raise CutRefused(f"select {op['id']}: FMA path without a precomputed delta is not modelled")
        fma = [{"id": "madd", "engine": "valu", "preds": preds}]
        return {
            "vselect": {"ops": [{"id": "op", "engine": "flow", "preds": preds}], "out": "op"},
            "fma": {"ops": fma, "out": "madd"},
        }
    if opc == "const_choice":
        return {
            "load": {"ops": [{"id": "op", "engine": "load", "preds": preds}], "out": "op"},
            "add_imm": {"ops": [{"id": "op", "engine": "flow", "preds": preds}], "out": "op"},
        }
    return None


def _with_alu_forms(op, alts, ssa, wset, t0, t1, inputs):
    """``alts`` plus the emitter's ALU derivations of ConstChoice ``op`` (see ``const_forms``)."""

    def resolve(p):
        if p in wset:
            return SITE_PRED + str(p)
        if ssa[p]["cycle"] >= t1:
            raise _Unrealisable
        nm = f"in{p}"
        inputs[nm] = {"ready": max(0, ssa[p]["cycle"] + 1 - t0), "words": 1}
        return nm

    listed = const_forms.const_alternatives(op, lambda p: p)
    if listed is None:
        raise CutRefused(f"const {op['id']}: the scheduler JSON lacks const_encodings; rebuild scheduler_rs")
    out = dict(alts)
    for enc, alt in listed.items():
        if enc in out:
            continue
        try:
            resolved = [resolve(p) for p in alt["ops"][0]["preds"]]
        except _Unrealisable:
            continue
        alt["ops"][0]["preds"] = resolved
        out[enc] = alt
    return out


class _Unrealisable(Exception):
    pass


def _source_encoding(op, lowered, ctx=None):
    """The alternative the source chose, and (alternative op id -> lowered op) for it."""
    mine = [lo for lo in lowered if lo.get("from_select_choice", lo.get("from_const_choice")) == op["id"]]
    if op["opcode"] == "select_choice":
        opcodes = sorted(lo["opcode"] for lo in mine)
        if opcodes == ["vselect"]:
            return "vselect", {"op": mine[0]}
        madd = [lo for lo in mine if lo["opcode"] == "multiply_add"]
        sub = [lo for lo in mine if lo["opcode"] != "multiply_add"]
        if len(madd) == 1 and len(sub) == op.get("select_fma_vector_ops", 2) - 1:
            return "fma", {"madd": madd[0], **({"sub": sub[0]} if sub else {})}
        raise CutRefused(f"select {op['id']}: source lowering {opcodes} is not vselect or the fma path")
    if op["opcode"] == "const_choice":
        if len(mine) == 1 and mine[0]["opcode"] == "const":
            return "load", {"op": mine[0]}
        if len(mine) == 1 and mine[0]["opcode"] == "add_imm":
            return "add_imm", {"op": mine[0]}
        if len(mine) == 1 and mine[0]["engine"] == "alu":
            if ctx is None or "alu" not in ctx["forms"]:
                raise CutRefused(
                    f"const {op['id']}: the source derived it on the ALU; offer --const-forms "
                    "load,add_imm,alu (ALU-derived constants are not described otherwise)"
                )
            return const_forms.source_alu_encoding(op, mine[0], ctx["d"]), {"op": mine[0]}
        raise CutRefused(f"const {op['id']}: source lowering {[lo['opcode'] for lo in mine]} not offered")
    return op["engine"], None


def cut(d, t0, t1, name=None, target="window", forms=("load", "add_imm"), *, address_forms=False):
    """``(instance, source schedule, report)`` for the window ``[t0, t1)`` of scheduler JSON ``d``.

    ``target="window"``: a model of the window (SCOPED, pinned boundary). ``target="scheduler"``: the
    whole program as a relaxation-compatible instance of the scheduler's own CP-SAT model (use
    ``[0, total cycles)``); refuses what that model has and this format does not describe.

    ``forms``: ConstChoice encodings offered. The default is today's (``load``, ``add_imm``);
    adding ``"alu"`` also offers every ALU derivation the emitter listed on the op
    (``const_encodings``, see ``const_forms``), unless a producer of an operand was issued
    after the window (that derivation cannot be realised under the pinned boundary and is left
    out). ALU source placements must match a listed derivation."""
    from .upper import first_fit

    if address_forms and target != "window":
        raise CutRefused("address forms must be scheduled in the choice instance before materialisation")
    if target not in ("window", "scheduler"):
        raise ValueError(f"unknown target {target!r}")
    if t1 <= t0:
        raise CutRefused("empty window")
    opts = d.get("run_options") or {}
    if (opts.get("cpsat_tuning") or {}).get("vector_literal_splats") or any(
        op.get("literal_splat_lanes") for op in d["ssa_ops"]
    ):
        raise CutRefused("per-lane vector literal splats are not modelled by the atomic SSA cut")
    if opts.get("greedy_split_shift") or opts.get("cpsat_split_shift_hint"):
        raise CutRefused(
            "split shifts are not modelled by the atomic SSA cut; use a witnessed physical region "
            "with per-lane issue times (solver.count_bounds physical-region)"
        )
    shift_on = opts.get("enable_valu_shift", True) and opts.get("valu_shift", "optimize") != "valu"
    if opts.get("enable_vbroadcast_elimination"):
        raise CutRefused("vbroadcast elimination (latency-0 edges) is not modelled")
    if target == "scheduler":
        # v1: refuse every scheduler-model feature Stage 1 does not relax (review S1b)
        if any(op.get("vector_const_alternatives") for op in d["ssa_ops"]):
            raise CutRefused("vector-constant alternatives and optional scalar roots are not modelled")
        if shift_on or opts.get("valu_shift", "optimize") == "alu":
            raise CutRefused(
                "VALU->ALU shifting (per-lane cycles, split shifts, forced shifts) is not relaxed in v1; "
                "use --valu-shift valu"
            )
        if any(o["engine"] == "shifted_valu" for o in d["ssa_ops"]):
            raise CutRefused("shifted vector ops present")
    ssa = {o["id"]: o for o in d["ssa_ops"] if o["engine"] != "barrier"}
    win = sorted(i for i, o in ssa.items() if t0 <= o["cycle"] < t1)
    if not win:
        raise CutRefused("no SSA op in the window")
    wset = set(win)
    if target == "window":
        _refuse_external_alu_reads(d, ssa, win, t1)
    if address_forms:
        # Store-to-operation latency-one edges carry ordering but no scratch value.
        # Edges wholly outside the pinned window cannot be affected by its schedule.
        for i, op in list(ssa.items()):
            edges = [e for e in (op.get("mem_deps") or ()) if i in wset or e["source"] in wset]
            if not edges:
                continue
            if any(e.get("latency") != 1 or e["source"] not in ssa or ssa[e["source"]].get("dest") for e in edges):
                raise CutRefused(f"op {i}: memory edge is not a latency-one store predecessor")
            ssa[i] = {**op, "dep_ids": sorted(set(op["dep_ids"]) | {e["source"] for e in edges})}
    elif any(o.get("mem_deps") for o in ssa.values()):
        raise CutRefused("memory edges are not modelled")
    consumers = collections.defaultdict(list)
    for o in ssa.values():
        for p in o["dep_ids"]:
            if p in ssa:
                consumers[p].append(o["id"])
    lowered_by_cycle = collections.defaultdict(list)
    for lo in d["ops"]:
        lowered_by_cycle[lo["cycle"]].append(lo)
    for i in win:
        if ssa[i]["engine"] == "eliminated_broadcast":
            raise CutRefused(f"op {i}: eliminated broadcast")
    sites, inputs, deadlines = [], {}, []
    source_ops, encoding, owned = {}, {}, set()
    for i in win:
        op = ssa[i]
        sid = str(i)
        alts = _alternatives(op, shift_on, opts, target, forms)
        # a forced --const-choice keeps only the forced form (alts then has one entry)
        if op["opcode"] == "const_choice" and "alu" in forms and len(alts) > 1:
            alts = _with_alu_forms(op, alts, ssa, wset, t0, t1, inputs)
        preds = []
        for p in op["dep_ids"]:
            if p not in ssa:
                continue
            if p in wset:
                preds.append(SITE_PRED + str(p))
            else:
                if ssa[p]["cycle"] >= t1:
                    raise CutRefused(f"op {i} reads op {p} issued after the window")
                nm = f"in{p}"
                inputs[nm] = {"ready": max(0, ssa[p]["cycle"] + 1 - t0), "words": _words(ssa[p])}
                preds.append(nm)
        for alt in alts.values():
            for o in alt["ops"]:
                o["preds"] = [x for x in o["preds"] if x != SITE_PRED + "?"] + preds
                o["words"] = _words(op)
        readers = []
        for c in sorted(set(consumers[i])):
            if c not in wset:
                if ssa[c]["cycle"] < t0:
                    raise CutRefused(f"op {c} before the window reads window op {i}")
                readers.append({"id": f"c{c}", "engine": "none", "deadline": ssa[c]["cycle"] - t0})
                deadlines.append(ssa[c]["cycle"] - t0)
        cohort = op["opcode"] if op["opcode"] in CHOICES else f"fixed:{op['engine']}"
        sites.append({"id": sid, "cohort_key": cohort, "alts": alts, "readers": readers})
        # source placement of this site
        enc, parts = _source_encoding(op, d["ops"], dict(d=d, forms=forms))
        if enc not in alts:
            raise CutRefused(f"op {i}: source form {enc} is not an alternative of the cut")
        encoding[sid] = enc
        if parts is None:
            lanes = [
                lo
                for c in (op["cycle"],)
                for lo in lowered_by_cycle[c]
                if lo["engine"] == "alu" and lo["id"] // SHIFT_LANE_FACTOR == i and lo["id"] >= SHIFT_LANE_FACTOR
            ]
            direct = [lo for lo in lowered_by_cycle[op["cycle"]] if lo["id"] == i and lo["engine"] == op["engine"]]
            shifted = bool(lanes) and not direct
            if shifted and len(lanes) != VEC:
                raise CutRefused(f"op {i}: shifted lanes span cycles (split shift)")
            if not shifted and not direct:
                raise CutRefused(f"op {i}: no lowered slot at its cycle")
            source_ops[f"{sid}.{enc}.op"] = dict(cycle=op["cycle"] - t0, shifted=shifted)
            owned |= {id(lo) for lo in (lanes if shifted else direct)}
        else:
            for oid, lo in parts.items():
                if not t0 <= lo["cycle"]:
                    raise CutRefused(f"op {i}: lowered part before the window")
                source_ops[f"{sid}.{enc}.{oid}"] = dict(cycle=lo["cycle"] - t0, shifted=False)
                owned.add(id(lo))
        out_cycle = max(o["cycle"] for n, o in source_ops.items() if n.startswith(f"{sid}.{enc}."))
        for r in readers:  # zero-slot: issue it as early as the source output allows
            source_ops[f"{sid}.r.{r['id']}"] = dict(cycle=out_cycle + 1, shifted=False)
    horizon = max([o["cycle"] for o in source_ops.values()] + deadlines + [t1 - 1 - t0]) + 1
    usage = collections.defaultdict(dict)
    for c in range(t0, t0 + horizon):
        cnt = collections.Counter(lo["engine"] for lo in lowered_by_cycle[c] if id(lo) not in owned)
        for e, k in cnt.items():
            if e not in ENGINES:
                raise CutRefused(f"cycle {c}: lowered engine {e} has no slot model")
            usage[e][str(c - t0)] = k
    inst = {
        "name": name or f"window_{t0}_{t1}",
        "resources": dict(CAPS),
        "scratch_words": int(d.get("scratch_size") or 1536),
        "horizon": horizon,
        "inputs": inputs,
        "setup": {},
        "sites": sites,
        "background": {"usage": {e: dict(v) for e, v in usage.items()}},
        "provenance": {
            "kind": "from-ssa window",
            "t0": t0,
            "t1": t1,
            "git_sha": d.get("git_sha"),
            "scope": (
                f"SCOPED to window [{t0}, {t1}) of one scheduler output (git_sha "
                f"{d.get('git_sha')}) with a PINNED boundary: input ready times, reader "
                "deadlines and background slot usage are copied from the source schedule. "
                "Deadlines use each later consumer's SSA cycle (for an FMA select that is its "
                "madd, so its earlier sub may read sooner than the deadline says). "
                "Window model: scratch of window values only; constant forms as listed. "
                "A statement about this window under these pins, not about "
                "the kernel."
            ),
        },
    }
    sched = {"encoding": encoding, "ops": source_ops}
    missing = set(required(inst, encoding)) ^ set(source_ops)
    if missing:
        raise CutRefused(f"source placement does not cover the cut's ops: {sorted(missing)[:5]}")
    addrs = first_fit(inst, sched)
    if addrs is None:
        raise CutRefused("window values do not fit the scratch at their source lifetimes")
    sched["addrs"] = addrs
    span = max(o["cycle"] for o in source_ops.values()) + 1
    v = validate(inst, sched, span)
    if not v["ok"]:
        raise CutRefused(f"source placement is not feasible in the cut: {v['errors'][:5]}")
    if address_forms:
        from scripts.address_forms_producer import fold

        sched["makespan"] = span
        inst, sched, folded = fold(inst, sched, d)
        if not folded["folded"]:
            raise CutRefused(f"no address-form site fits the window: {folded['refused'][:3]}")
        inst["provenance"]["address_forms"] = folded
    choice_sites = [s["id"] for s in inst["sites"] if len(s["alts"]) > 1]
    # the digest of the bytes cut_file writes (json.dump, indent=1), so a saved cut matches
    inst["_sha256"] = hashlib.sha256(
        json.dumps({k: v for k, v in inst.items() if k != "_sha256"}, indent=1).encode()
    ).hexdigest()
    return (
        inst,
        dict(sched, makespan=span),
        dict(ops=len(win), choice_sites=choice_sites, horizon=horizon, source_makespan=span),
    )


def cut_file(path, t0, t1, out=None, forms=("load", "add_imm"), *, address_forms=False):
    with open(path) as f:
        d = json.load(f)
    inst, sched, rep = cut(d, t0, t1, forms=forms, address_forms=address_forms)
    if out:
        with open(out, "w") as f:
            json.dump({k: v for k, v in inst.items() if k != "_sha256"}, f, indent=1)
    return inst, sched, rep
