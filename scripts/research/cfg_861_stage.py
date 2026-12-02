"""Prove the public 861's first dispatch stage against the reference semantics, values included.

The first stage is the root ``jump_indirect`` at pc 772 and its 64 two-bundle cases (see
docs/research/public-861-dispatch.md). Each case routes one depth-3 record per lane
for two items (lanes a and b): it XORs the node into the lane's hash word (the round-14
prehash XOR) and stores both children (round 15's operands) to memory.

The proof (verification/cfg_dataflow.py):

1. Replays the 772-bundle straight-line prefix symbolically from the frozen header. Every
   path reaches pc 772 in one state with no path condition.
2. Runs the dispatch: pc 772 plus every one of the 64 cases, which exit into the next
   stage's table, merged into one state at the exits.
3. Builds the select-form summary independently of the case table. It executes the
   stage's common slots (identical in all 64 cases, checked) on the same entry state,
   and in place of the six case-varying slots it writes the reference semantics:

       idx  = 7 + 4*b11 + 2*b12 + b13,  b_r = val_r & 1 = (h_r & 1) ^ 1
       x    = h13 ^ B ^ tree[idx]                       (scratch, per lane)
       mem[A_right] = B ^ tree[2*idx + 2],  mem[A_left] = B ^ tree[2*idx + 1]

   Here h_r is the lane's hash word without the final stage constant
   B = 0xB55A4F09 (the 861 defers it; B is the last HASH_STAGES constant and is odd), and
   tree[i] is initial memory at forest_p + i = 7 + i. The bits h_r & 1 are the six
   leaves of the target term. They split into the two lanes' hash chains by
   subterm containment (h11 inside h12 inside h13), and the chain that ends in the
   XOR's own input word is that lane's. The case table, the target encoding and the
   record table in scratch are not used: they are what is proved.
4. Proves that the merged dispatch state equals the summary on every scratch word and
   memory word the stage writes, for all inputs (congruence, then Z3 under the array
   theory with the hash words free).

Reported assumptions: Assumption D for address pairs with an unbounded value set (count
and an example); the prefix's hash words are taken from the replay and are not proved here
to equal reference_kernel2's round values (a straight-line value proof of the prefix is
separate work).

    uv run python -m scripts.research.cfg_861_stage artifacts/public-kernels/861.kernel.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from solver.finite_jump_domains import frozen_header  # noqa: E402
from verification.cfg_dataflow import CfgMachine, Equality, Prover, State, _show  # noqa: E402
from verification.kernel_dataflow import Terms  # noqa: E402

PROGRAM_SHA256 = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
HASH_FINAL_CONSTANT = 0xB55A4F09  # problem.HASH_STAGES[-1]: ("^", 0xB55A4F09, "^", ">>", 16)
ROOT_JUMP = 772


def _subterms(terms: Terms, t: int) -> set[int]:
    out, stack = set(), [t]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.add(cur)
        node = terms.defs[cur]
        if node[0] not in ("const", "in"):
            stack.extend(node[1:])
    return out


def _varying(code, pcs, offset):
    """Slots (engine, index) that differ across the family's cases at bundle `offset`."""
    base = code[pcs[0] + offset]
    vary = []
    for engine, slots in base.items():
        for i in range(len(slots)):
            if len({tuple(code[p + offset][engine][i]) for p in pcs}) > 1:
                vary.append((engine, i))
    shapes = {tuple((e, len(s)) for e, s in sorted(code[p + offset].items())) for p in pcs}
    return vary, len(shapes) == 1


def _dests(engine, slot):
    """Scratch words a slot writes."""
    if engine in ("store", "debug") or slot[0] in ("jump", "jump_indirect", "cond_jump", "cond_jump_rel", "halt"):
        return []
    if engine == "valu" or slot[0] in ("vload", "vselect"):
        return list(range(slot[1], slot[1] + 8))
    if slot[0] == "load_offset":
        return [slot[1] + slot[3]]
    return [slot[1]]


def _strip(bundle, drop):
    out = {}
    for engine, slots in bundle.items():
        kept = [list(s) for i, s in enumerate(slots) if (engine, i) not in drop]
        if engine == "flow":
            kept = [s for s in kept if s[0] not in ("jump", "jump_indirect", "cond_jump", "cond_jump_rel")]
        if kept:
            out[engine] = kept
    return out


def prove_stage(code, header):
    terms = Terms()
    prover = Prover(terms)
    machine = CfgMachine(terms, prover, header=header, order="time")
    t0 = time.time()
    (entry_final,) = machine.run(code, exits={ROOT_JUMP})
    entry = machine.last_states[0]
    assert entry.pc == ROOT_JUMP and entry.cond == (), "prefix did not reach the root jump on one path"
    prefix_seconds = time.time() - t0
    read = lambda st, a: st.scratch[a] if a in st.scratch else machine.initial_scratch(a)  # noqa: E731

    # --- the dispatch ------------------------------------------------------------------
    target_reg = code[ROOT_JUMP]["flow"][0][1]
    target = read(entry, target_reg)
    split = prover.split(target)
    cases = [v for v, _ in split]
    vary1, same1 = _varying(code, cases, 0)
    vary2, same2 = _varying(code, cases, 1)
    next_reg = code[cases[0] + 1]["flow"][0][1]
    written = {
        d
        for p in (ROOT_JUMP, *cases, *(c + 1 for c in cases))
        for e, slots in code[p].items()
        for s in slots
        for d in _dests(e, s)
    }
    assert next_reg not in written, "next-stage target is written inside the stage"
    exits = {v for v, _ in prover.split(read(entry, next_reg))}
    machine.alias_count, machine.alias_pairs = 0, {}
    t1 = time.time()
    finals = machine.run(code, start=entry, exits=exits)
    dispatch_seconds = time.time() - t1
    assert len(finals) == 1
    merged = machine.last_states[0]
    stage_alias = machine.alias_report()

    # --- the select-form summary ------------------------------------------------------
    alu1 = [i for e, i in vary1 if e == "alu"]
    xor_slots = [code[cases[0]]["alu"][i] for i in alu1]
    leaves = prover.leaves(target)
    hashes = [terms.defs[leaf][2] for leaf in leaves]
    lanes = []
    for op, dest, h_word, _src in xor_slots:
        assert op == "^"
        h13 = read(entry, h_word)
        chain = sorted((h for h in hashes if h in _subterms(terms, h13)), key=lambda h: len(_subterms(terms, h)))
        assert len(chain) == 3 and chain[-1] == h13, "lane bits are not one hash chain"
        lanes.append({"dest": dest, "h_word": h_word, "chain": chain})
    B = terms.const(HASH_FINAL_CONSTANT)
    one = terms.const(1)

    def tree(index_term):
        return terms.mem(terms.binop("+", terms.const(header[4]), index_term))

    for lane in lanes:
        b11, b12, b13 = (terms.binop("^", terms.binop("&", h, one), one) for h in lane["chain"])
        idx = terms.binop(
            "+",
            terms.const(7),
            terms.binop(
                "+", terms.binop("*", terms.const(4), b11), terms.binop("+", terms.binop("*", terms.const(2), b12), b13)
            ),
        )
        lane["idx"] = idx
        lane["node"] = terms.binop("^", B, tree(idx))
        two_idx = terms.binop("*", terms.const(2), idx)
        lane["left"] = terms.binop("^", B, tree(terms.binop("+", two_idx, one)))
        lane["right"] = terms.binop("^", B, tree(terms.binop("+", two_idx, terms.const(2))))

    # Which child field each varying store carries (first case: right child at the
    # record's +0 word, left at +1, node at +2) and which lane: lane a's two stores issue
    # with the XORs in the first bundle, lane b's in the second (checked by the proof).
    def child_of(slot):
        src_rec = slot[2]
        node_words = {code[c]["alu"][alu1[0]][3] for c in cases}
        if src_rec + 2 in node_words:
            return "right"
        if src_rec + 1 in node_words:
            return "left"
        raise AssertionError("store source is not a record child field")

    spec_machine = CfgMachine(terms, prover, header=header)
    spec_machine.code = code
    state = State(ROOT_JUMP, dict(entry.scratch), dict(entry.memory), (), entry.cycles)
    (state,) = spec_machine.step([_strip(code[ROOT_JUMP], set())], State(0, *_fields(state)))
    pre_b1 = state
    (state,) = spec_machine.step([_strip(code[cases[0]], set(vary1))], State(0, *_fields(state)))
    scratch, memory = dict(state.scratch), dict(state.memory)
    for lane in lanes:
        scratch[lane["dest"]] = terms.binop("^", read(pre_b1, lane["h_word"]), lane["node"])
    for e, i in vary1:
        if e == "store":
            slot = code[cases[0]]["store"][i]
            spec_machine.store(memory, read(pre_b1, slot[1]), lanes[0][child_of(slot)])
    state = State(0, scratch, memory, (), state.cycles)
    pre_b2 = state
    (state,) = spec_machine.step([_strip(code[cases[0] + 1], set(vary2))], state)
    memory = dict(state.memory)
    for e, i in vary2:
        slot = code[cases[0] + 1]["store"][i]
        spec_machine.store(memory, read(pre_b2, slot[1]), lanes[1][child_of(slot)])
    summary = State(0, dict(state.scratch), memory, (), state.cycles)

    # --- compare --------------------------------------------------------------------
    eq = Equality(terms, prover, merged.cond)
    words = {
        w
        for w in set(merged.scratch) | set(summary.scratch)
        if read(merged, w) != read(entry, w) or read(summary, w) != read(entry, w)
    }
    addrs = set(merged.memory) | set(summary.memory)
    failures, z3_words = [], 0
    t2 = time.time()
    for w in sorted(words):
        got, want = read(merged, w), read(summary, w)
        if got != want:
            z3_words += 1
        ok, detail = eq(got, want)
        if not ok:
            failures.append(f"s[{w}]: {_show(terms, got)} vs {_show(terms, want)} ({detail})")
    for a in sorted(addrs):
        got = merged.memory.get(a, machine.initial_memory(a))
        want = summary.memory.get(a, machine.initial_memory(a))
        if got != want:
            z3_words += 1
        ok, detail = eq(got, want)
        if not ok:
            failures.append(f"mem[{_show(terms, a)}]: differs ({detail})")
    compare_seconds = time.time() - t2
    cycles = prover.values(merged.cond, merged.cycles, 8)
    return {
        "status": "PROVED" if not failures else "REFUTED",
        "failures": failures[:5],
        "entry_cycle": terms.const_value(entry.cycles),
        "cases": len(cases),
        "case_pcs": [min(cases), max(cases)],
        "next_stage_targets": len(exits),
        "common_shape_identical": same1 and same2,
        "varying_slots": {"bundle1": vary1, "bundle2": vary2},
        "lanes": [{"xor_dest": lane["dest"], "hash_word": lane["h_word"]} for lane in lanes],
        "store_addresses": [
            _show(terms, read(pre_b1 if e == "b1" else pre_b2, code[cases[0] + o]["store"][i][1]))
            for e, o, vary in (("b1", 0, vary1), ("b2", 1, vary2))
            for eng, i in vary
            if eng == "store"
        ],
        "stage_cycles": sorted(c - terms.const_value(entry.cycles) for c in cycles),
        "words_compared": len(words) + len(addrs),
        "words_needing_z3": z3_words,
        "z3_queries": prover.queries,
        "assumption_d_pairs_in_stage": stage_alias[0],
        "assumption_d_example": (
            f"{_show(terms, stage_alias[1][0][0])} vs {_show(terms, stage_alias[1][0][1])} at pc {stage_alias[1][0][2]}"
            if stage_alias[1]
            else None
        ),
        "seconds": {
            "prefix": round(prefix_seconds, 1),
            "dispatch": round(dispatch_seconds, 1),
            "compare": round(compare_seconds, 1),
        },
    }


def _fields(state: State):
    return state.scratch, state.memory, state.cond, state.cycles


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("tape", type=Path, help="public 861 kernel JSON (docs/research/public-kernels)")
    args = ap.parse_args()
    kernel = json.loads(args.tape.read_text())
    code = kernel["instrs"]
    digest = hashlib.sha256(json.dumps(code, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    if digest != PROGRAM_SHA256:
        raise SystemExit(f"unexpected program digest {digest}")
    result = prove_stage(code, frozen_header(kernel))
    print(json.dumps(result, indent=1))
    return 0 if result["status"] == "PROVED" else 1


if __name__ == "__main__":
    sys.exit(main())
