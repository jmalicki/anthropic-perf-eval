"""Discover pure affine vector components in the paid SSA and count their output supports."""

import argparse
from collections import Counter, defaultdict
from functools import cache
import json
from pathlib import Path

from study import MASK, VLEN, destination, operands, signed


def sum_terms(a, b, scale=1):
    terms = Counter(a)
    for vreg, coefficient in b.items():
        terms[vreg] += scale * coefficient
    return {v: amount & MASK for v, amount in terms.items() if amount & MASK}


def discover(ssa):
    ops = ssa["ssa_ops"]
    defs = {destination(op): op for op in ops if destination(op) is not None}
    owner = {
        lane: int(group) for group, lanes in ssa["vector_group_lanes"].items() if int(group) in defs for lane in lanes
    }
    users = defaultdict(list)
    for op in ops:
        for reg in operands(op):
            users[reg].append(op)
            if reg in owner:
                users[owner[reg]].append(op)
            # An assembled vector can be a consumer of individual lane defs.
            if reg not in defs:
                for lane in ssa["vector_group_lanes"].get(str(reg), ()):
                    if lane in defs:
                        users[lane].append(op)
    selected_literals = {o["from_const_choice"]: o for o in ssa["ops"] if "from_const_choice" in o}

    @cache
    def constant(v):
        op = defs.get(v)
        if op is None:
            return None
        opcode = op["opcode"]
        if opcode in ("const", "const_choice"):
            value = op["srcs"][0]["Imm"] & MASK
            if opcode == "const":
                return value
            concrete = selected_literals.get(op["id"], {})
            slot = concrete.get("slot", [])
            if slot and (slot[0] == "const" or (slot[0] == "add_imm" and concrete["reads"] == [0])):
                if value == int(slot[-1]) & MASK:
                    return value
            return None
        refs = operands(op)
        if opcode == "==" and len(refs) == 2 and refs[0] == refs[1]:
            return 1
        parts = [constant(x) for x in refs]
        if None in parts:
            return None
        if opcode == "vbroadcast" and len(parts) == 1:
            return parts[0]
        if len(parts) == 2:
            left, right = parts
            f = {
                "+": lambda: left + right,
                "-": lambda: left - right,
                "*": lambda: left * right,
                "<<": lambda: left << right if right < 32 else 0,
                ">>": lambda: left >> right if right < 32 else 0,
            }
            if opcode in f:
                return f[opcode]() & MASK
        return None

    def group(op):
        return (op.get("region") or {}).get("group")

    @cache
    def scalar(v):
        exact = constant(v)
        if exact is not None:
            return exact, {}
        op = defs.get(v, {})
        code = op.get("opcode")
        if code in ("+", "-", "*") and op["dest"].endswith("_s"):
            (c, a), (d, b) = (scalar(x) for x in operands(op))
            if code == "+":
                return (c + d) & MASK, sum_terms(a, b)
            if code == "-":
                return (c - d) & MASK, sum_terms(a, b, -1)
            if not a or not b:
                return c * d & MASK, sum_terms({}, b, c) if not a else sum_terms({}, a, d)
        return 0, {v: 1}

    @cache
    def uniform(v):
        exact = constant(v)
        if exact is not None:
            return exact, {}
        op = defs.get(v, {})
        code = op.get("opcode")
        refs = operands(op) if op else ()
        if code == "vbroadcast":
            return scalar(refs[0])
        if code in ("+", "-", "*") and op["dest"].endswith("_v") and len(refs) == 2:
            values = [uniform(x) for x in refs]
            if None not in values:
                (c, a), (d, b) = values
                if code == "+":
                    return (c + d) & MASK, sum_terms(a, b)
                if code == "-":
                    return (c - d) & MASK, sum_terms(a, b, -1)
                if not a or not b:
                    return c * d & MASK, sum_terms({}, b, c) if not a else sum_terms({}, a, d)
        return None

    def boolean(v):
        producer = defs.get(v, {})
        return producer.get("opcode") == "&" and any(constant(x) == 1 for x in operands(producer))

    @cache
    def form(v, cohort):
        # Uniform exact words or non-participating boundary registers. An
        # address-load or hash bit stays atomic across every consumer.
        if (uniform_value := uniform(v)) is not None:
            offset, terms = uniform_value
            return offset, {("uniform", tuple(sorted(terms.items()))): 1} if terms else {}, ()
        op = defs.get(v)
        if not op or cohort is None or group(op) != cohort or not op["dest"].endswith("_v"):
            return 0, {v: 1}, ()
        code = op["opcode"]
        refs = operands(op)
        args = [form(x, cohort) for x in refs] if code in ("+", "-", "*", "multiply_add", "vselect") else []
        if code in ("+", "-") and len(args) == 2:
            (c, a, _), (d, b, _) = args
            factor = 1 if code == "+" else -1
            return (c + factor * d) & MASK, sum_terms(a, b, factor), refs
        if code in ("*", "multiply_add") and len(args) in (2, 3):
            (c, a, _), (d, b, _) = args[:2]
            if a and b:
                return 0, {v: 1}, ()
            e, extra, _ = args[2] if len(args) == 3 else (0, {}, ())
            if not a:
                terms = sum_terms(extra, b, c)
            else:
                terms = sum_terms(extra, a, d)
            return (c * d + e) & MASK, terms, refs
        if code == "vselect" and len(args) == 3:
            pred, _, _ = refs
            bool_pred = boolean(pred)
            (_, _, _), (c, a, _), (d, b, _) = args
            if bool_pred and a == b:
                return d, sum_terms(b, {pred: 1}, (c - d) & MASK), refs
            # An unknown uniform bias difference is a caller-supplied
            # coefficient. Keep the affected value atomic in this census.
        return 0, {v: 1}, ()

    affine = {}
    for op in ops:
        v = destination(op)
        if v is not None and op["dest"].endswith("_v") and form(v, group(op))[2]:
            affine[v] = op

    edges = {v: set() for v in affine}
    for v in affine:
        for x in form(v, group(affine[v]))[2]:
            if x in affine and group(affine[x]) == group(affine[v]):
                edges[v].add(x)
                edges[x].add(v)

    def normalize_header(terms):
        """Expand uniform affine aliases onto their actual scalar SSA leaves."""
        result = {}
        for atom, weight in terms.items():
            if isinstance(atom, tuple):
                tag, sources = atom
                assert tag == "uniform"
                result = sum_terms(result, dict(sources), weight)
            else:
                result = sum_terms(result, {atom: weight})
        return result

    visited = set()
    families = []
    for v in affine:
        if v in visited:
            continue
        pending = [v]
        members = set()
        while pending:
            x = pending.pop()
            if x in members:
                continue
            members.add(x)
            pending.extend(edges[x] - members)
        visited.update(members)
        sinks = [x for x in sorted(members) if any(destination(o) not in members for o in users[x])]
        if len(sinks) < 2:
            continue
        # Each admitted operator combines at most two genuinely nonconstant
        # operands. To join N distinct free leaves needs at least N−1 such
        # operations, even when intermediate results are reused by other sinks.
        forms = [form(x, group(affine[x])) for x in sinks]
        normalized = [(offset, normalize_header(terms)) for offset, terms, _ in forms]
        least = max(0, max(len(terms) - 1 for _, terms in normalized))
        phases = Counter()
        roles = Counter()
        for x in members:
            op = affine[x]
            region = op.get("region") or {}
            phases[f"{region.get('round')}:{region.get('kind')}"] += 1
            roles[f"{op['engine']}:{op['opcode']}"] += 1
        families.append(
            dict(
                phases=dict(phases),
                roles=dict(roles),
                groups=sorted({group(affine[x]) for x in members}),
                members=sorted(affine[x]["id"] for x in members),
                outputs=[affine[x]["id"] for x in sinks],
                nominal_support=[len(terms) for _, terms, _ in forms],
                outputs_support=[len(terms) for _, terms in normalized],
                normalized_outputs=[(offset, sorted(terms.items())) for offset, terms in normalized],
                terminal_boolean_inputs=sorted(v for v in normalized[-1][1] if boolean(v)),
                bounded_issue_retirement=len(members) - least,
            )
        )
    return families, len(affine)


def read_once_obstruction(ssa, tape, families):
    """Check the extra multi-output gate under both actual ABI header values."""
    import z3

    from scripts.research.constant_issue_repair import checked_layouts

    [header] = [
        op for op in ssa["ssa_ops"] if op["opcode"] == "vload" and op["cycle"] == 0 and op.get("var_type") == "pointer"
    ]
    # The original physical header read uses base scratch zero and stores
    # eight consecutive header words. Check it on the same input tape.
    [lowered] = [op for op in ssa["ops"] if op["id"] == header["id"]]
    slot = [lowered["slot"][0], *map(int, lowered["slot"][1:])]
    if slot[0] != "vload" or slot[-1] != 0 or slot not in tape["instrs"][0]["load"]:
        raise ValueError("the actual header-pointer load was not authenticated")
    pointers = ssa["vector_group_lanes"][str(destination(header))]
    headers = [layout.header() for layout in checked_layouts(tape)]
    a, b = (dict(zip(pointers[4:6], h[4:6], strict=True)) for h in headers)
    result = []
    for family in families:
        _, first = family["normalized_outputs"][0]
        _, last = family["normalized_outputs"][-1]
        early, terminal = dict(first), dict(last)
        private = set(family["terminal_boolean_inputs"])
        if private != terminal.keys() - a.keys() or not terminal.keys() & a.keys():
            raise ValueError("terminal support includes a non-Boolean or unauthenticated uniform input")
        common_bits = early.keys() & terminal.keys() & private
        if not common_bits:
            raise ValueError("first demanded output shares no Boolean term with the terminal output")
        changed = next((v for v in sorted(common_bits) if early[v] != terminal[v]), None)
        if changed is None:
            raise ValueError("read-once path has no changing shared coefficient")
        prefix_delta = sum((b[v] - a[v]) * early.get(v, 0) for v in a) & MASK
        terminal_delta = sum((b[v] - a[v]) * terminal.get(v, 0) for v in a) & MASK
        if prefix_delta != 1 or terminal_delta != 1:
            raise ValueError("both actual ABIs must move the physical endpoints by one word")

        # With #bits plus one uniform input a minimal binary DAG is a
        # read-once tree. An early address on its unique header path has
        # one ABI-independent multiplier. This cannot satisfy both the
        # observed ABI difference and the changed coefficient of one bit.
        path_scale = z3.BitVec("read_once_path_scale", 32)
        solver = z3.Solver()
        solver.add(path_scale * prefix_delta == terminal_delta)
        solver.add(path_scale * early[changed] == terminal[changed])
        if solver.check() != z3.unsat:
            raise ValueError("early address can have a fixed read-once path multiplier")
        result.append(
            dict(
                group=family["groups"][0],
                early=family["outputs"][0],
                terminal=family["outputs"][-1],
                shared_bit=changed,
                early_coefficient=signed(early[changed]),
                terminal_coefficient=signed(terminal[changed]),
                abi_deltas=[prefix_delta, terminal_delta],
                minimum_lane_operations=len(private) + 1,
            )
        )
    return dict(pointer_words=[list(h[4:6]) for h in headers], cohorts=result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--kernel", type=Path, help="price the remaining engines from the paired physical tape")
    parser.add_argument(
        "--setup-receipt", type=Path, help="apply the separately replayed shared-bias arithmetic credit"
    )
    args = parser.parse_args()
    ssa = json.loads(args.ssa.read_bytes())
    families, all_affine_ops = discover(ssa)
    census = Counter()
    for f in families:
        label = tuple(sorted(f["phases"].items()))
        census[label] += 1
    data = dict(
        discovered_vector_issues=all_affine_ops,
        multi_output=len(families),
        families=families,
        phase_shapes=[(label, count) for label, count in sorted(census.items())],
        active_lanes=VLEN * sum(len(f["members"]) for f in families),
    )
    if args.setup_receipt and not args.kernel:
        parser.error("--setup-receipt requires --kernel")
    if args.kernel:
        from scripts.research.constant_issue_repair import instruction_digest

        tape = json.loads(args.kernel.read_bytes())
        code = tape["instrs"]
        totals = Counter()
        for bundle in code:
            totals.update({engine: len(slots) for engine, slots in bundle.items()})
        if args.setup_receipt:
            receipt = json.loads(args.setup_receipt.read_bytes())
            assert receipt["instructions"] == instruction_digest(code)
            observed = receipt["cases"]["fixed_physical"]["open"]["physical"]
            assert observed["cycles"] == len(code) and len(observed["dual_abi_symbolic"]) == 2
            totals = Counter(observed["full_issues"])
        # A lane-wise constant-scaled affine gate has at most two
        # nonconstant operands. Grant all FLOW its maximum vector width.
        minimum_lane_gates = VLEN * sum(len(f["members"]) - f["bounded_issue_retirement"] for f in families)
        cohort_flow = sum(count for f in families for role, count in f["roles"].items() if role.startswith("flow:"))
        cohort_arithmetic = VLEN * sum(
            count for f in families for role, count in f["roles"].items() if role.startswith("valu:")
        )
        outside_flow = totals["flow"] - cohort_flow
        outside_arithmetic = totals["alu"] + totals["valu"] * VLEN - cohort_arithmetic
        horizon = 860

        def price(gates):
            def work(h):
                return outside_arithmetic + max(0, gates - VLEN * (h - outside_flow))

            return dict(
                minimum_lane_gates=gates,
                horizon=horizon,
                required_arithmetic_at_horizon=work(horizon),
                arithmetic_credit_ceiling_at_horizon=outside_arithmetic + cohort_arithmetic - work(horizon),
                floor=next(h for h in range(outside_flow, len(code) + 1) if work(h) <= 60 * h),
            )

        data["port_relaxation"] = dict(
            **price(minimum_lane_gates),
            cohort_flow=cohort_flow,
            cohort_arithmetic=cohort_arithmetic,
            outside_flow=outside_flow,
            outside_arithmetic=outside_arithmetic,
        )
        obstruction = read_once_obstruction(ssa, tape, families)
        obstruction["port_relaxation"] = price(
            VLEN * sum(cohort["minimum_lane_operations"] for cohort in obstruction["cohorts"])
        )
        data["read_once_obstruction"] = obstruction
    args.output.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
