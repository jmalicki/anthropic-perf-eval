"""Count-bounds choice producer for the three-bit packet address forms (a / b / c).

Interface: docs/research/count_bounds_interface.md (feat/compiler-count-bounds). Materialised by the
recorded build option ``address_forms`` (scheduler_rs transform/address_forms.rs), keyed by site
or legacy destination VReg id. Template identities: verification/address_form_templates.py.

match_sites(d)            structural matcher over a scheduler output JSON (no rounds/groups assumed):
                          a vector multiply_add ``addr = P * s + base`` whose 8 lanes each feed one
                          VLOAD, P read only by addr, P = 4*b0 + 2*b1 + b2 over three Boolean leaves
                          (``x & 1``), checked exhaustively in 32-bit arithmetic. Returns per site the
                          address op, its exclusive cone (the baseline cover's private ops), the bits,
                          base/stride/offset/two definitions and the shared broadcast of 3 if read.
fold(inst, sched, d)      turn the single-op sites of each matched cone in a cut instance
                          (solver.count_bounds.from_ssa.cut) into ONE site ``ssa:<address id>`` with
                          alternatives a (the baseline cone, as emitted), b, c; the broadcast of 3
                          can become optional setup when all readers are folded and its predecessors
                          need no scratch. Otherwise it stays fixed in the window.
                          The source placement is carried over and re-validated.
materialise(choices, d)   {site id: enc} -> build options {"address_forms": {key: enc}}.

Refusals (a site stays as fixed single-op sites, never with a missing alternative): any cone op,
the address op, a needed offset/two definition missing or outside the cut, a shifted cone op, or an
alternative op that the cut cannot express. multiply_add is never shiftable (no ALU form).
"""

from __future__ import annotations

import collections
import itertools
import json

M = 1 << 32
SETUP = "bcast3"


def _vid(x):
    return x["VReg"]["id"] if isinstance(x, dict) and "VReg" in x else None


def _out(o):
    return int(o["dest"][1:].split("_")[0]) if o.get("dest") else None


class _G:
    def __init__(self, d):
        self.ops = {o["id"]: o for o in d["ssa_ops"]}
        self.def_of = {_out(o): o for o in d["ssa_ops"] if o.get("dest")}
        self.readers = collections.defaultdict(list)
        for o in d["ssa_ops"]:
            for x in o["srcs"]:
                v = _vid(x)
                if v is not None:
                    self.readers[v].append(o)
        self.lanes = {int(k): v for k, v in d.get("vector_group_lanes", {}).items()}
        self._c = {}

    def const(self, v):
        """The constant `v` holds in every lane, if shown: constants, broadcasts, and ALU/VALU
        ops (`multiply_add` included) of known constants, as `ValueFacts` does in Rust. VReg 0
        is the reserved zero register; `x == x` is 1 whatever x holds (the ones vector of
        `vector-constants`, which reads the zero register as a vector)."""
        if v in self._c:
            return self._c[v]
        o, r = self.def_of.get(v), None
        if v == 0 and o is None:
            r = 0
        elif o is not None:
            s = o["srcs"]
            ids = [_vid(x) for x in s]
            if o["opcode"] in ("const", "const_choice") and "Imm" in s[0]:
                r = s[0]["Imm"] % M
            elif o["opcode"] == "vbroadcast":
                r = self.const(ids[0])
            elif o["opcode"] == "==" and len(ids) == 2 and ids[0] is not None and ids[0] == ids[1]:
                r = 1
            elif o["opcode"] == "multiply_add" and len(ids) == 3 and None not in ids:
                a, b, c = (self.const(x) for x in ids)
                if None not in (a, b, c):
                    r = (a * b + c) % M
            elif o["engine"] in ("alu", "valu") and len(s) == 2 and None not in ids:
                a, b = (self.const(x) for x in ids)
                if a is not None and b is not None:
                    r = _bin(o["opcode"], a, b)
        self._c[v] = r
        return r


def _bin(op, a, b):
    return {
        "+": (a + b) % M,
        "-": (a - b) % M,
        "*": (a * b) % M,
        "^": a ^ b,
        "&": a & b,
        "|": a | b,
        "<<": (a << b) % M if b < 32 else 0,
        ">>": a >> b if b < 32 else 0,
        "==": int(a == b),
    }.get(op)


def _is_bit(g, v):
    o = g.def_of.get(v)
    return bool(o) and o["opcode"] == "&" and any(_vid(x) is not None and g.const(_vid(x)) == 1 for x in o["srcs"])


def _eval(g, v, env):
    if v in env:
        return env[v]
    c = g.const(v)
    if c is not None:
        return c
    o = g.def_of[v]
    s = [_vid(x) for x in o["srcs"]]
    if o["opcode"] == "vselect":
        return _eval(g, s[1], env) if _eval(g, s[0], env) else _eval(g, s[2], env)
    if o["opcode"] == "multiply_add":
        return (_eval(g, s[0], env) * _eval(g, s[1], env) + _eval(g, s[2], env)) % M
    r = _bin(o["opcode"], _eval(g, s[0], env), _eval(g, s[1], env))
    if r is None:
        raise KeyError(o["opcode"])
    return r


def _leaves(g, v, seen):
    if v in seen or g.const(v) is not None:
        return set()
    seen.add(v)
    if _is_bit(g, v):
        return {v}
    o = g.def_of.get(v)
    if o is None:
        return {None}
    out = set()
    for x in o["srcs"]:
        w = _vid(x)
        out |= _leaves(g, w, seen) if w is not None else {None}
    return out


def _cone(g, addr):
    """Ops whose results are read only inside {addr} + cone (exclusive), excluding bits/constants."""
    inside = {addr["id"]}
    cand = []
    stack = [g.def_of[_vid(addr["srcs"][0])]]
    while stack:
        o = stack.pop()
        if o["id"] in inside or o in cand:
            continue
        cand.append(o)
        for x in o["srcs"]:
            v = _vid(x)
            if v is not None and g.const(v) is None and not _is_bit(g, v) and v in g.def_of:
                stack.append(g.def_of[v])
    changed = True
    while changed:
        changed = False
        for o in cand:
            if o["id"] in inside:
                continue
            v = _out(o)
            rd = g.readers[v] + [r for ln in g.lanes.get(v, []) for r in g.readers[ln]]
            if rd and all(r["id"] in inside for r in rd):
                inside.add(o["id"])
                changed = True
    return sorted(i for i in inside if i != addr["id"])


def _offset_def(g, base_scalar, word, before):
    for o in g.ops.values():
        if o["id"] >= before or o["engine"] != "alu" or o["opcode"] not in ("+", "-") or not o.get("dest"):
            continue
        a, c = (_vid(x) for x in o["srcs"])
        cv = g.const(c) if c is not None else None
        if a != base_scalar or cv is None or (cv if o["opcode"] == "+" else -cv) % M != word % M:
            continue
        for r in g.readers[_out(o)]:
            if r["id"] < before and r["engine"] == "valu" and r["opcode"] == "vbroadcast":
                return r
    return None


def match_sites(d):
    g = _G(d)
    sites = []
    for a in d["ssa_ops"]:
        if a["engine"] != "valu" or a["opcode"] != "multiply_add" or not a.get("dest") or a.get("trace_id") is not None:
            continue
        dest = _out(a)
        lanes = g.lanes.get(dest, [])
        if len(lanes) != 8 or any(
            len(g.readers[ln]) != 1
            or g.readers[ln][0]["engine"] != "load"
            or g.readers[ln][0]["opcode"] != "vload"
            or len(g.readers[ln][0]["srcs"]) != 1
            for ln in lanes
        ):
            continue
        p, s, b = (_vid(x) for x in a["srcs"])
        stride = g.const(s)
        base = g.def_of.get(b)
        path = g.def_of.get(p)
        if (
            stride is None
            or base is None
            or base["engine"] != "valu"
            or base["opcode"] != "vbroadcast"
            or base["id"] >= a["id"]
            or path is None
            or p in (s, b)
        ):
            continue
        if [r["id"] for r in g.readers[p]] != [a["id"]] or any(g.readers[ln] for ln in g.lanes.get(p, [])):
            continue
        leaves = _leaves(g, p, set())
        if len(leaves) != 3 or None in leaves:
            continue
        try:
            order = next(
                (
                    perm
                    for perm in itertools.permutations(sorted(leaves))
                    if all(
                        _eval(g, p, dict(zip(perm, bits))) == 4 * bits[0] + 2 * bits[1] + bits[2]
                        for bits in itertools.product((0, 1), repeat=3)
                    )
                ),
                None,
            )
        except (KeyError, IndexError):
            continue
        if order is None:
            continue
        base_scalar = _vid(base["srcs"][0])
        offs = {0: base}
        for k in (1, 2, 3):
            offs[k] = _offset_def(g, base_scalar, stride * 2 * k, a["id"])
        two = next((o for v, o in g.def_of.items() if o["opcode"] == "vbroadcast" and g.const(v) == 2), None)
        cone = _cone(g, a)
        reads3 = sorted(
            {
                _vid(x)
                for i in cone
                for x in g.ops[i]["srcs"]
                if _vid(x) is not None and g.const(_vid(x)) == 3 and g.def_of[_vid(x)]["opcode"] == "vbroadcast"
            }
        )
        sites.append(
            dict(
                address=a["id"],
                dest=dest,
                stride=stride if stride < M // 2 else stride - M,
                stride_op=g.def_of[s]["id"],
                bits=[g.def_of[v]["id"] for v in order],
                cone=cone,
                offsets={k: (o["id"] if o else None) for k, o in offs.items()},
                odd_offsets={
                    k: op["id"] if (op := _offset_def(g, base_scalar, stride * k, a["id"])) else None
                    for k in (1, 3, 5, 7)
                },
                two=two["id"] if two else None,
                bcast3=[g.def_of[v]["id"] for v in reads3],
                region=a.get("region"),
            )
        )
    return sites


def _templates(refs):
    """Alternatives b and c with preds as cut references (``site:<id>`` or input names)."""
    b0, b1, b2 = refs["bits"]
    off = refs["off"]
    b = {
        "ops": [
            {"id": "low", "engine": "flow", "preds": [b1, off[1], off[0]], "words": 8},
            {"id": "high", "engine": "flow", "preds": [b1, off[3], off[2]], "words": 8},
            {"id": "pre", "engine": "flow", "preds": [b0, "high", "low"], "words": 8},
            {"id": "addr", "engine": "valu", "preds": [b2, refs["stride"], "pre"], "words": 8},
        ],
        "out": "addr",
    }
    c = {
        "ops": [
            {"id": "pre", "engine": "flow", "preds": [b0, off[2], off[0]], "words": 8},
            {"id": "t", "engine": "valu", "preds": [b1, refs["two"], b2], "words": 8},
            {"id": "addr", "engine": "valu", "preds": ["t", refs["stride"], "pre"], "words": 8},
        ],
        "out": "addr",
    }
    return b, c


def full_offset_template(bits, even, odd):
    """Seven FLOW choices over eight already available scaled offsets."""
    offsets = {2 * k: v for k, v in even.items()} | odd
    b0, b1, b2 = bits

    def mux(name, bit, yes, no):
        return {"id": name, "engine": "flow", "preds": [bit, yes, no], "words": 8}

    ops = [mux(f"low{i}", b0, offsets[i + 4], offsets[i]) for i in range(4)]
    ops += [mux("even", b1, "low2", "low0"), mux("odd", b1, "low3", "low1")]
    ops.append(mux("addr", b2, "odd", "even"))
    return {"ops": ops, "out": "addr"}


def fold(inst, sched, d):
    """Fold every matched address site of the cut into one three-alternative site (see module doc)."""
    from solver.count_bounds.from_ssa import _words
    from solver.count_bounds.instance import SITE_PRED, check_format
    from solver.count_bounds.upper import first_fit
    from solver.count_bounds.validate import validate

    g = _G(d)
    inst = json.loads(json.dumps({k: v for k, v in inst.items() if k != "_sha256"}))
    sched = json.loads(json.dumps(sched))
    by_id = {s["id"]: s for s in inst["sites"]}
    model_readers = collections.defaultdict(set)
    for site in inst["sites"]:
        for alt in site["alts"].values():
            for op in alt["ops"]:
                for pred in op["preds"]:
                    if pred.startswith(SITE_PRED):
                        model_readers[pred[len(SITE_PRED) :]].add(site["id"])
    report = dict(folded=[], refused=[], setup=None)

    def ref(op_id):
        """How the cut names the value of SSA op `op_id` for a reader (site or input)."""
        if op_id is None:
            return None
        sid = str(op_id)
        if sid in by_id:
            return SITE_PRED + sid
        nm = f"in{op_id}"
        if nm in inst["inputs"]:
            return nm
        op = g.ops.get(op_id)
        t0 = inst["provenance"]["t0"]
        if op is None or op.get("cycle") is None or not 0 <= op["cycle"] < t0:
            return None
        # An operand needed only by b or c may have no baseline reader inside the
        # window. Its value still has to be live at entry in the source.
        dest = _out(op)
        readers = g.readers[dest] + [r for lane in g.lanes.get(dest, ()) for r in g.readers[lane]]
        if not any(r["cycle"] >= t0 for r in readers):
            return None
        inst["inputs"][nm] = {"ready": max(0, op["cycle"] + 1 - t0), "words": _words(op)}
        return nm

    matched = match_sites(d)
    bc3_ids = {i for s in matched for i in s["bcast3"]}

    def refs_for(site):
        return dict(
            bits=[ref(i) for i in site["bits"]],
            stride=ref(site["stride_op"]),
            two=ref(site["two"]),
            off={k: ref(v) for k, v in site["offsets"].items()},
        )

    def basic_refusal(site, refs):
        need = [site["address"]] + site["cone"]
        if any(str(i) not in by_id for i in need):
            return "address op or cone op outside the cut"
        if None in refs["bits"] or refs["stride"] is None or refs["two"] is None or None in refs["off"].values():
            return "a definition b or c needs (bit, stride, offset, vector 2) is not available in the cut"
        cover = {str(i) for i in need}
        for i in need:
            fixed = by_id[str(i)]
            if len(fixed["alts"]) != 1:
                return f"cone op {i} itself has an alternative"
            if i != site["address"] and (fixed.get("readers") or model_readers[str(i)] - cover):
                return f"cone op {i} has a reader outside the cover"
            enc, alt = next(iter(fixed["alts"].items()))
            source_op = sched["ops"].get(f"{i}.{enc}.op")
            if len(alt["ops"]) != 1 or source_op is None or source_op.get("shifted"):
                return f"cone op {i} is not a single unshifted op"
        return None

    candidate_refs = {s["address"]: refs_for(s) for s in matched}
    refusals = {s["address"]: basic_refusal(s, candidate_refs[s["address"]]) for s in matched}
    active = [s for s in matched if not refusals[s["address"]]]
    # A broadcast whose value enters the window is a pinned input. A broadcast with any
    # surviving consumer is a regular operation. Only exclusive broadcasts can become setup.
    setups = {}
    for b3 in sorted(bc3_ids):
        site = by_id.get(str(b3))
        if not site or site.get("readers"):
            continue
        covered = {i for s in active if b3 in s["bcast3"] for i in s["cone"]}
        readers = {r["id"] for r in g.readers[_out(g.ops[b3])]} | {int(i) for i in model_readers[str(b3)]}
        if not readers or not readers <= covered:
            continue
        preds = {p for alt in site["alts"].values() for o in alt["ops"] for p in o["preds"]}
        if any(p not in inst["inputs"] or inst["inputs"][p]["words"] for p in preds):
            # Setup records can express a release, but cannot retain a live input.
            continue
        setups[b3] = f"{SETUP}_{b3}"

    for s in matched:
        aid = str(s["address"])
        why = refusals[s["address"]]
        if why:
            report["refused"].append(dict(site=aid, reason=why))
            continue
        refs = candidate_refs[s["address"]]
        # alternative a: the emitted cone + address op, preds remapped to local names / setup
        local = {str(i): f"o{i}" for i in s["cone"]}
        local[aid] = "addr"
        a_ops = []
        for i in s["cone"] + [s["address"]]:
            site = by_id[str(i)]
            ((enc, alt),) = site["alts"].items()
            ((op,),) = [alt["ops"]]
            preds = []
            for p in op["preds"]:
                q = p[len(SITE_PRED) :] if p.startswith(SITE_PRED) else None
                if q in local:
                    preds.append(local[q])
                elif q is not None and int(q) in setups:
                    preds.append(setups[int(q)])
                else:
                    preds.append(p)
            a_ops.append({**op, "id": local[str(i)], "preds": preds})
        b, c = _templates(refs)
        addr_site = by_id[aid]
        new = {
            "id": aid,
            "cohort_key": "three_bit_address",
            "baseline": "a",
            "alts": {"a": {"ops": a_ops, "out": "addr"}, "b": b, "c": c},
            "readers": addr_site.get("readers", []),
            "ext": {"address_forms": {"dest_vreg": s["dest"], "cone": s["cone"], "region": s["region"]}},
        }
        # A window can reuse whole-graph offset setup only if every extra broadcast
        # is already present and available as an input or operation in this cut.
        if all(op_id is not None for op_id in s["odd_offsets"].values()):
            odd = {k: ref(v) for k, v in s["odd_offsets"].items()}
            if all(v is not None for v in odd.values()):
                new["alts"]["d"] = full_offset_template(refs["bits"], refs["off"], odd)
        # source placement: the emitted cover is alternative a
        for i in s["cone"] + [s["address"]]:
            enc = sched["encoding"].pop(str(i))
            src = sched["ops"].pop(f"{i}.{enc}.op")
            sched["ops"][f"{aid}.a.{local[str(i)]}"] = src
        sched["encoding"][aid] = "a"
        for i in s["cone"]:
            del by_id[str(i)]
        by_id[aid] = new
        report["folded"].append(aid)
    for b3, setup_name in setups.items():
        sid = str(b3)
        site = by_id.pop(sid)
        ((enc, alt),) = site["alts"].items()
        ((op,),) = [alt["ops"]]
        rel = max((inst["inputs"][p]["ready"] for p in op["preds"]), default=0)
        inst["setup"][setup_name] = {
            "engine": op["engine"],
            "words": op.get("words", 8),
            "release": rel,
            "external_readers": False,
        }
        sched["ops"][f"setup_{setup_name}"] = sched["ops"].pop(f"{sid}.{enc}.op")
        sched["encoding"].pop(sid)
    report["setup"] = {str(i): n for i, n in setups.items()}
    inst["sites"] = [by_id[k] for k in by_id]
    check_format(inst)
    addrs = first_fit(inst, sched)
    if addrs is None:
        raise ValueError("folded source placement does not fit scratch")
    sched["addrs"] = addrs
    v = validate(inst, sched, sched.get("makespan"))
    if not v["ok"]:
        raise ValueError(f"folded source placement invalid: {v['errors'][:5]}")
    return inst, sched, report


def site_key(site):
    """The site's stable key "r<round>.g<group>" (kernel_build_args.address_form_key), or None
    when its region does not name one round and one group."""
    region = site.get("region") or {}
    if region.get("round") is None or region.get("group") is None:
        return None
    return f"r{region['round']}.g{region['group']}"


def address_forms_by_dest(forms, sites):
    """Resolve semantic and legacy keys to destination VReg ids on the pre-address graph."""
    from kernel_build_args import address_form_key

    dests = {s["dest"] for s in sites}
    by_key = collections.defaultdict(list)
    for site in sites:
        by_key[site_key(site)].append(site["dest"])
    out = {}
    for raw_key, form in (forms or {}).items():
        key = address_form_key(raw_key)
        if isinstance(key, str):
            hits = by_key.get(key, [])
        else:
            hits = [key] if key in dests else []
        if len(hits) != 1:
            raise ValueError(f"address_forms key {raw_key!r} does not name exactly one matched site")
        (dest,) = hits
        if dest in out:
            raise ValueError(f"address_forms: site {key} named twice")
        out[dest] = form
    return out


def to_site_keys(forms, d):
    """Migrate an address-form map on the graph that the legacy IDs were captured on."""
    sites = match_sites(d)
    keys = {s["dest"]: site_key(s) for s in sites}
    counts = collections.Counter(keys.values())
    out = {}
    for dest, form in address_forms_by_dest(forms, sites).items():
        key = keys[dest]
        if key is None or counts[key] != 1:
            raise ValueError(f"address_forms: destination v{dest} has no unique semantic site key")
        out[key] = form
    return out


def materialise(choices, d):
    """{address site id: enc} -> {"address_forms": {key: enc}} for the build.

    Keys are the sites' (round, group), "r<R>.g<G>", which survive any renumbering of the
    emission's ids; a site whose region does not name one round and group (none today) falls
    back to its destination VReg id, valid only for this emission."""
    sites = match_sites(d)
    by_addr = {str(s["address"]): s for s in sites}
    counts = collections.Counter(site_key(s) for s in sites)
    out = {}
    for sid, enc in choices.items():
        if enc not in ("a", "b", "c", "d"):
            raise ValueError(f"site {sid}: unknown address form {enc!r}")
        if str(sid) not in by_addr:
            raise ValueError(f"site {sid} is not a matched three-bit address site of this emission")
        site = by_addr[str(sid)]
        key = site_key(site)
        out[key if key is not None and counts[key] == 1 else site["dest"]] = enc
    return {"address_forms": out}


def rematch_packet_addresses(graph, seed_forms, original):
    """Carry graph-local choices through uniquely matched semantic packet sites.

    Capture semantic identities with seed_forms on the original pre-address
    graph. Pass None for seed_forms and those same identities on the new one.
    """
    sites = {}
    for site in match_sites(graph):
        key = (site["region"]["round"], site["region"]["group"])
        if key in sites:
            raise ValueError(f"ambiguous packet address identity {key}")
        sites[key] = site
    if seed_forms is not None:
        try:
            by_dest = address_forms_by_dest(seed_forms, sites.values())
        except ValueError as exc:
            raise ValueError("seed address map does not fit its pre-address graph") from exc
        original = {key: by_dest[site["dest"]] for key, site in sites.items() if site["dest"] in by_dest}
    if not original.keys() <= sites.keys():
        raise ValueError("seed packet addresses unavailable")
    encoding = {str(sites[key]["address"]): form for key, form in original.items()}
    return original, encoding, materialise(encoding, graph)


def implements(scheduler, encoding, baseline):
    """Check that a materialised scheduler JSON lowered each address site as selected.

    ``encoding``: {address site id (baseline SSA id): enc}; ``baseline``: the baseline scheduler JSON
    the ids refer to. For each site, the op that defines the site's destination VReg in the
    materialised program must have the selected template's shape:
      a: the baseline address op (same opcode and the same source VRegs);
      b: multiply_add(b2, s, pre) with pre = vselect(b0, vselect(b1, .., ..), vselect(b1, .., ..));
      c: multiply_add(t, s, pre) with t = multiply_add(b1, 2, b2) and pre = vselect(b0, .., ..);
    and run_options.address_forms must name the same form (absent = a)."""
    d = scheduler if isinstance(scheduler, dict) else json.load(open(scheduler))
    base = baseline if isinstance(baseline, dict) else json.load(open(baseline))
    sites = match_sites(base)
    by_addr = {str(s["address"]): s for s in sites}
    bops = {o["id"]: o for o in base["ssa_ops"]}
    graph = _G(d)
    def_of = graph.def_of
    recorded = address_forms_by_dest((d.get("run_options") or {}).get("address_forms"), sites)
    checked, bad = [], []
    for sid, enc in encoding.items():
        s = by_addr.get(str(sid))
        if s is None:
            bad.append(f"site {sid}: not an address site of the baseline")
            continue
        op = def_of.get(s["dest"])
        srcs = [_vid(x) for x in op["srcs"]] if op else []
        bsrcs = [_vid(x) for x in bops[s["address"]]["srcs"]]
        bits = [_out(bops[i]) for i in s["bits"]]

        def select_arms(v, cond):
            o = def_of.get(v)
            if o is None or o["engine"] != "flow" or o["opcode"] != "vselect":
                return None
            bit, yes, no = map(_vid, o["srcs"])
            return (yes, no) if bit == cond else None

        (base_scalar,) = map(_vid, bops[s["offsets"][0]]["srcs"])

        def is_offset(v, index, factor=2):
            word = factor * index * s["stride"] % M
            if word == 0 and v == bsrcs[2]:
                return True
            vector = def_of.get(v)
            if vector is None or vector["opcode"] != "vbroadcast":
                return False
            (scalar,) = map(_vid, vector["srcs"])
            calc = def_of.get(scalar)
            if calc is None or calc["engine"] != "alu" or calc["opcode"] not in ("+", "-"):
                return False
            lhs, rhs = map(_vid, calc["srcs"])
            constant = graph.const(rhs)
            return (
                lhs == base_scalar
                and constant is not None
                and (constant if calc["opcode"] == "+" else -constant) % M == word
            )

        def check_offsets(arms, yes, no):
            return arms is not None and is_offset(arms[0], yes) and is_offset(arms[1], no)

        ok = False
        if op is not None and op["opcode"] == "multiply_add" and op["engine"] == "valu":
            if enc == "a":
                ok = srcs == bsrcs
            elif enc == "b":
                arms = select_arms(srcs[2], bits[0])
                ok = (
                    srcs[0] == bits[2]
                    and srcs[1] == bsrcs[1]
                    and arms is not None
                    and check_offsets(select_arms(arms[0], bits[1]), 3, 2)
                    and check_offsets(select_arms(arms[1], bits[1]), 1, 0)
                )
            elif enc == "c":
                t = def_of.get(srcs[0])
                ok = (
                    srcs[1] == bsrcs[1]
                    and t is not None
                    and t["opcode"] == "multiply_add"
                    and _vid(t["srcs"][0]) == bits[1]
                    and graph.const(_vid(t["srcs"][1])) == 2
                    and _vid(t["srcs"][2]) == bits[2]
                    and check_offsets(select_arms(srcs[2], bits[0]), 2, 0)
                )
        if enc == "d" and op is not None:

            def tree_matches(v, level, offset):
                if level < 0:
                    return is_offset(v, offset, factor=1)
                arms = select_arms(v, bits[level])
                return (
                    arms is not None
                    and tree_matches(arms[0], level - 1, offset + (4 >> level))
                    and tree_matches(arms[1], level - 1, offset)
                )

            ok = tree_matches(s["dest"], 2, 0)
        if recorded.get(s["dest"], "a") != enc:
            ok = False
        (checked if ok else bad).append(f"site {sid}={enc}" + ("" if ok else ": kernel does not implement it"))
    if bad:
        raise ValueError("; ".join(bad[:5]))
    return dict(checked=checked)
