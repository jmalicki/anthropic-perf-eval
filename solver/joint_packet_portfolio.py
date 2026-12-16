"""Screen native packet, mux and child-bank alternatives together."""

from collections import Counter, defaultdict
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from problem import HASH_STAGES, SLOT_LIMITS, VLEN
from scripts.address_forms_producer import match_sites
from scripts.inspect_schedule import Schedule
from scripts.research.ssa_slot_cut import IssuedGraph
from solver.count_bounds.leased_records import inventory
from solver.count_bounds.record_layouts import verify_shape
from solver.ordinary_packet_layout import require_ordinary

ENGINES = ("alu", "valu", "flow", "load", "store")
PORTS = (*ENGINES, "lanes")
SEARCH_BUDGET = 1.0


def cost(issues):
    return {e: issues[e] for e in ENGINES} | {"lanes": issues["alu"] + VLEN * issues["valu"]}


def region(op):
    return op.get("region") or {}


def place(options, folder, *, emit_only=False):
    import scheduler_rs

    output = folder / "source.json"
    trial = dict(
        options,
        use_cpsat=False,
        window_contract_json=None,
        broadcast_reload_limit=0,
        force_broadcast_reload=False,
        force_zero_gap=None,
        enable_scratch_tightening=None,
        output_json=str(output),
        export_error_json=False,
        speculative_build=True,
        emit_only=emit_only,
        verbose=False,
    )
    tag = options.get("greedy_alt_policy") == "tag"
    if tag:
        trial["greedy_alt_policy"] = "off"
    if (tag or options.get("broadcast_reload_limit") or options.get("window_contract_json")) and options.get(
        "run_options_json"
    ):
        metadata = json.loads(options["run_options_json"])
        if tag:
            metadata["greedy_alt_policy"] = "off"
        metadata.pop("window_contract", None)
        metadata.pop("broadcast_reload_limit", None)
        metadata.pop("force_broadcast_reload", None)
        trial["run_options_json"] = json.dumps(metadata)
    tape, stats = scheduler_rs.build_tick_tock_kernel_ssa(**trial)
    source = json.loads(output.read_bytes())
    return {"instrs": tape}, source, stats


def with_metadata(options, **updates):
    metadata = json.loads(options["run_options_json"]) | updates
    return dict(options, **updates, run_options_json=json.dumps(metadata))


def with_receipt(options, report):
    metadata = json.loads(options["run_options_json"]) | {"auto_joint_packet_portfolio": report}
    return dict(options, run_options_json=json.dumps(metadata))


def assignment(options, forms, routes):
    return with_metadata(
        options,
        address_forms={f"r{r}.g{g}": mode for (r, g), mode in forms.items()},
        packet_child_dedicated_bank=bool(routes),
        packet_child_shared_bank_sites=routes or None,
    )


def mux_options(options, displacements):
    return with_metadata(
        options,
        transform=[*options["transform"], "parallel-mux-fma"],
        parallel_mux_displacements=list(displacements),
    )


def mux_catalogue(options, folder):
    _, source, _ = place(mux_options(options, ()), folder, emit_only=True)
    prefix = "parallel-mux-displacement:"
    return source, {
        int(name.removeprefix(prefix)): size for name, size in source["transform_sites"] if name.startswith(prefix)
    }


def covers(source):
    result = {}
    for site in match_sites(source):
        r, g = (site.get("region") or {}).get("round"), (site.get("region") or {}).get("group")
        if r is None or g is None:
            continue
        offsets = site["offsets"]
        modes = ["a"]
        if all(offsets[i] is not None for i in (1, 2, 3)):
            modes.append("b")
        if offsets[2] is not None:
            modes.append("c")
        if len(modes) > 1:
            result[r, g] = modes
    return result


def record_chain_sites(source):
    """Match actual hash inputs and mirrored parent-to-child coordinate uses."""
    groups = source["run_options"]["batch_size"] // VLEN
    _, _, _, (_, _, _, _, _, _, address, _, _, _) = inventory(source, stored_child=True)
    defs, indices, hashes, consumers = {}, {}, {}, {}
    addresses = defaultdict(list)
    loads = defaultdict(dict)
    for op in source["ssa_ops"]:
        props = region(op)
        site = props.get("round"), props.get("depth"), props.get("group")
        name = props.get("kind", "")
        dest = op.get("dest")
        if dest:
            defs[dest] = op
        operands = Schedule.operand_names(op)
        if name == "tree_access:gather":
            if op["opcode"] == "-" and dest and dest.endswith("_v"):
                addresses[site].append((dest, operands))
            if op["opcode"] == "load" and len(operands) == 1:
                loads[site].setdefault(operands[0], []).append(dest)
        if name == "hash" and dest:
            hashes[site] = dest
        if name == "node_xor" and all(type(value) is int for value in site):
            consumers[site] = op
        if name == "index_step" and op["opcode"] == "multiply_add":
            indices[site] = dest, operands

    def broadcast_literal(value, literal):
        op = defs.get(value, {})
        operands = Schedule.operand_names(op)
        if op.get("opcode") != "vbroadcast" or len(operands) != 1:
            return False
        scalar = defs.get(operands[0], {})
        return scalar.get("opcode") in {"const", "const_choice"} and scalar.get("srcs") == [{"Imm": literal}]

    def lane_names(word):
        if not word.endswith("_v"):
            return ()
        return tuple(f"v{lane}_s" for lane in source["vector_group_lanes"].get(word[1:-2], ()))

    def vreg(word):
        return int(word[1:-2]), "vector" if word.endswith("_v") else "scalar"

    visits, cached, transitions = defaultdict(set), defaultdict(set), defaultdict(set)
    for (rnd, depth, group), op in consumers.items():
        parts = Schedule.operand_names(op)
        if not depth or op["opcode"] != "^" or len(parts) != 2 or parts[0] == parts[1]:
            continue
        # The state input belongs to the same item group and immediately
        # preceding visit. Earlier traversal wraps cannot be record successors.
        previous = rnd - 1, depth - 1, group
        if parts[0] != hashes.get(previous):
            continue
        payload = defs.get(parts[1], {})
        props = region(payload)
        kind = props.get("kind", "")
        if (props.get("round"), props.get("depth"), props.get("group")) != (rnd, depth, group):
            continue
        visit = rnd, depth
        if kind.startswith("tree_access:") and kind != "tree_access:gather":
            if payload.get("opcode") in {"select_choice", "vselect"}:
                visits[visit].add(group)
                cached[visit].add(group)
            continue
        if kind != "tree_access:gather" or payload.get("opcode") != "^":
            continue
        fields = Schedule.operand_names(payload)
        if len(fields) != 2 or not broadcast_literal(fields[1], HASH_STAGES[-1][1]):
            continue
        slot = rnd, depth, group
        load_sources = loads[slot]
        for dest, operands in addresses[slot]:
            if len(operands) != 2 or address(vreg(operands[0])) != (4, (1 << (depth + 1)) - 2):
                continue
            lane_loads = lane_names(dest)
            if len(lane_loads) != VLEN or set(lane_loads) != load_sources.keys():
                continue
            values = [load_sources[lane] for lane in lane_loads]
            if any(len(value) != 1 for value in values) or tuple(v[0] for v in values) != lane_names(fields[0]):
                continue
            visits[visit].add(group)
            dest, args = indices.get(previous, (None, ()))
            if len(args) != 3 or dest != operands[1] or not broadcast_literal(args[1], 2):
                continue
            bit = defs.get(args[2], {})
            bit_site = region(bit)
            bit_args = Schedule.operand_names(bit)
            if (
                bit.get("opcode") != "&"
                or (bit_site.get("round"), bit_site.get("depth"), bit_site.get("group")) != previous
                or len(bit_args) != 2
                or bit_args[0] != hashes.get(previous)
                or not broadcast_literal(bit_args[1], 1)
            ):
                continue
            ancestor = indices.get((rnd - 2, depth - 2, group))
            if ancestor is not None and ancestor[0] == args[0]:
                transitions[visit].add(group)

    all_groups = set(range(groups))
    required = {(r, d) for r, d, _ in consumers if d}
    # Every visit to a physical depth must agree on all group payloads,
    # including later traversals through the same table.
    matched = {site for site, users in visits.items() if users == all_groups}
    incomplete_depths = {d for _, d in required - matched}
    matched = {(r, d) for r, d in matched if d not in incomplete_depths}
    successors = {site for site, users in transitions.items() if users == all_groups and site in matched}
    boundaries = {d for r, d in matched if (r + 1, d + 1) in successors and cached[r, d] == all_groups}
    return matched, successors, boundaries


def record_chain_layouts(options, source):
    """Generate adjacent two-level leases for typed full-group access chains."""
    visits, transitions, boundaries = record_chain_sites(source)
    if not boundaries:
        return
    first = min(boundaries)
    rounds, batch = options["rounds"], options["batch_size"]
    groups = batch // VLEN
    for fields in ([2, 0, 1], [0, 1, 2]):
        records, parents, children = [], set(), set()
        offset, depth = 0, first
        while 0 < depth < 31:
            current = {r for r, d in visits if d == depth and r + 1 < rounds}
            if not current or any((r + 1, depth + 1) not in transitions for r in current):
                break
            if records and any(r - 1 not in children or (r, depth) not in transitions for r in current):
                break
            words = (1 << depth) * len(fields)
            read_end = offset + words - len(fields) + VLEN
            if read_end > 2 * batch:
                break
            records.append(dict(depth=depth, offset=offset, fields=fields, lease_values=read_end > batch))
            offset += words
            parents.update(current)
            children.update(r + 1 for r in current)
            depth += 2
            if len(records) < 2:
                continue
            raw = {r for r, d in transitions if d == depth and r - 1 in children}
            carries = {r for r in parents if r - 1 in children} | raw
            yield (
                list(records),
                {
                    "packet_groups": 0,
                    "packet_levels": 2,
                    "shallow_packet_groups": [],
                    "packet_child_dedicated_bank": False,
                    "packet_child_shared_bank_sites": None,
                    "packet_grandchild_shared_sink": False,
                    "relax_dead_sink_waw": False,
                    "parallel_mux_displacements": None,
                    "packet_strided_selects": [[r, g, 2] for r in sorted(children) for g in range(groups)]
                    if fields == [2, 0, 1]
                    else None,
                    "packet_address_flow_bias": False,
                    "packet_address_reuse_prefix": [groups if r in carries else 0 for r in range(rounds)],
                    "deep_pointer_mode": "window-flow" if raw else "off",
                    "deep_pointer_prefix": [groups if r in raw else 0 for r in range(rounds)] if raw else None,
                },
            )


def choose_record_chain(ordinary, fallback, *, score=None):
    """Price typed record providers against the already selected public program."""
    import scheduler_rs

    require_ordinary(ordinary)
    batch = ordinary["batch_size"]
    if not ordinary["values_only"] or batch < VLEN or batch % VLEN:
        return fallback
    # A refused trial is recorded and leaves the incumbent (`selected`, `best`) unchanged.
    errors = (
        scheduler_rs.ScratchBudgetExceeded,
        scheduler_rs.ScratchAllocationFailed,
        OSError,
        KeyError,
        IndexError,
        ValueError,
    )
    chain_rules = [
        "coalesce-loads",
        "pure-cse",
        "affine-packet-address",
        "pack-xor",
        "vector-constants",
        "hash-tail-fold",
        "header-read",
        "pointer-increments",
    ]
    report = {"selected": "fallback", "trials": []}
    selected = fallback
    with TemporaryDirectory(prefix="packet-record-chain-") as scratch:
        folder = Path(scratch)
        try:
            _, semantic_source, _ = place(ordinary, folder, emit_only=True)
            layouts = list(record_chain_layouts(ordinary, semantic_source))
            if not layouts:
                return fallback
            tape, _, stats = place(fallback, folder)
            if stats["budget_exceeded"]:
                return fallback
            best = score(tape["instrs"]) if score is not None else stats["cycles"]
        except errors:
            return fallback
        report["fallback_cycles"] = best
        for records, layout in layouts:
            label = "/".join(str(record["depth"]) for record in records) + (
                "/child-first" if records[0]["fields"] == [2, 0, 1] else "/root-first"
            )
            candidate = with_metadata(
                fallback, **layout, transform=chain_rules, address_forms=None, packet_records=records
            )
            candidate["packet_records"] = json.dumps(records)
            try:
                _, source, _ = place(candidate, folder, emit_only=True)
                verify_shape(source, records)
                offered = covers(source)
                forms = {}
                for (rnd, group), modes in offered.items():
                    key = f"r{rnd}.g{group}"
                    mode = (fallback.get("address_forms") or {}).get(key)
                    if mode in modes:
                        forms[key] = mode
                candidate = with_metadata(candidate, address_forms=forms or None)
                tape, _, stats = place(candidate, folder)
                if stats["budget_exceeded"]:
                    raise ValueError("native placement exceeds scratch budget")
                measured = score(tape["instrs"]) if score is not None else stats["cycles"]
                issues = Counter(e for b in tape["instrs"] for e, slots in b.items() for _ in slots)
            except errors as error:
                report["trials"].append({"name": label, "refused": str(error)})
                continue
            report["trials"].append(
                {
                    "name": label,
                    "cycles": measured,
                    "native_cycles": stats["cycles"],
                    "peak": stats["peak_live"],
                    "work": cost(issues),
                    "records": records,
                }
            )
            if measured < best:
                best, selected = measured, candidate
                report["selected"] = label
    metadata = json.loads(selected["run_options_json"]) | {"auto_packet_record_chain": report}
    return dict(selected, run_options_json=json.dumps(metadata))


def child_windows(reference, source, eligible):
    graph = IssuedGraph(reference, source)
    defs = {op["dest"]: op["id"] for op in source["ssa_ops"] if op.get("dest")}
    incoming = defaultdict(list)
    for op in source["ssa_ops"]:
        key = region(op).get("round"), region(op).get("group")
        if key in eligible and op["opcode"] in {"vselect", "select_choice"}:
            incoming[key].append(op)
    result = {}
    for key, matches in incoming.items():
        if len(matches) != 1:
            continue
        (select,) = matches
        bit = select["srcs"][0]["VReg"]
        owner = defs[f"v{bit['id']}_{bit['width'][0]}"]
        ready = max(issue[0] for issue in graph.by_owner[owner]) + 1
        uses = {
            reader[0]
            for writer in graph.by_owner[select["id"]]
            for writer_, reader in graph.scratch
            if writer == writer_
        }
        if uses:
            result[key] = {"ready": ready, "due": min(uses)}
    return result


def bank_durations(source, eligible):
    found = {}
    ops = {op["id"]: op for op in source["ssa_ops"]}
    for op in ops.values():
        key = region(op).get("round"), region(op).get("group")
        if key not in eligible or op["opcode"] != "vload":
            continue
        feeders = [ops[edge["source"]] for edge in op.get("mem_deps", ()) if edge["kind"] == "raw"]
        stores = [
            feeder
            for feeder in feeders
            if feeder["opcode"] == "store" and (region(feeder).get("round"), region(feeder).get("group")) == key
        ]
        if len(stores) >= 2 * VLEN:
            found[key] = (len(stores) + SLOT_LIMITS["store"] - 1) // SLOT_LIMITS["store"] + 1
    return found


def paid_traffic(source, tape, placed):
    logical = defaultdict(Counter)
    for op in source["ssa_ops"]:
        logical[region(op).get("group")][op["engine"]] += 1
    bound = IssuedGraph(tape, placed)
    for issues in logical.values():
        for engine in ("flow", "load", "store"):
            issues[engine] = 0
    for issue in bound.owner:
        if issue[1] in {"flow", "load", "store"}:
            logical[bound.region(issue).get("group")][issue[1]] += 1
    return {group: cost(issues) for group, issues in logical.items()}


def catalogue(base, addresses, children, folder, refusals):
    import scheduler_rs

    rows = []
    for form, bank in product(("a", "b", "c"), (False, True)):
        forms = {site: form if form in arms else "a" for site, arms in addresses.items()}
        routes = sorted(children) if bank else []
        options = assignment(base, forms, routes)
        try:
            source, cohorts = mux_catalogue(options, folder)
        except ValueError as error:
            refusals.append({"address": form, "bank": bank, "reason": str(error)})
            continue
        modes = [(), *((delta,) for delta in sorted(cohorts))]
        if len(cohorts) > 1:
            modes.append(tuple(sorted(cohorts)))
        if bank:
            for site, duration in bank_durations(source, children).items():
                record = children[site]
                record["duration"] = max(record.get("duration", 0), duration)
        for mode in modes:
            control = mux_options(options, mode)
            try:
                if mode:
                    _, source, _ = place(control, folder, emit_only=True)
                tape, placed, stats = place(control, folder)
                if stats["budget_exceeded"]:
                    raise ValueError("native calibration exceeds the scratch budget")
                work = paid_traffic(source, tape, placed)
            except (scheduler_rs.ScratchBudgetExceeded, scheduler_rs.ScratchAllocationFailed, ValueError) as error:
                refusals.append({"address": form, "bank": bank, "cohort": mode, "reason": str(error)})
                continue
            rows.append({"form": form, "bank": bank, "cohort": mode, "work": work})
    return rows


def project(addresses, children, rows, *, hard, require_fma):
    from ortools.sat.python import cp_model

    addresses = {tuple(site): arms for site, arms in addresses}
    children = {tuple(site): record for site, record in children}
    group_sites = {site[-1]: site for site in children}
    groups = {site[-1] for site in addresses}
    if len(groups) != len(addresses) or len(group_sites) != len(children) or groups != group_sites.keys():
        raise ValueError("requires one early cover and one child route per matched group")
    model = cp_model.CpModel()
    cohorts = {tuple(row["cohort"]) for row in rows}
    guards = {mode: model.new_bool_var(f"cohort_{mode}") for mode in sorted(cohorts)}
    model.add_exactly_one(list(guards.values()))
    if require_fma:
        model.add_bool_or([guard for mode, guard in guards.items() if mode])
    work = dict.fromkeys(PORTS, 0)
    for mode, guard in guards.items():
        startup = [row["work"].get("null", dict.fromkeys(PORTS, 0)) for row in rows if tuple(row["cohort"]) == mode]
        for e in PORTS:
            work[e] += guard * max(counts[e] for counts in startup)
    horizon = max(record["due"] for record in children.values()) + sum(
        record["duration"] for record in children.values()
    )
    capacity_bound = sum(
        sum(group["lanes"] + group["flow"] + group["load"] + group["store"] for group in row["work"].values())
        for row in rows
    )
    decisions = {}
    intervals, delays = [], []
    for site, arms in sorted(addresses.items()):
        group = site[-1]
        menu = decisions[group] = []
        for row in rows:
            form, bank, mode = row["form"], row["bank"], tuple(row["cohort"])
            if form not in arms:
                continue
            literal = model.new_bool_var(f"arm_{group}_{form}_{bank}_{mode}")
            model.add_implication(literal, guards[mode])
            paid = row["work"][str(group)]
            for e in PORTS:
                work[e] += literal * paid[e]
            menu.append((form, bank, literal))
        model.add_exactly_one([literal for _, _, literal in menu])
        bank = model.new_bool_var(f"bank_{group}")
        model.add(bank == sum(literal for _, routed, literal in menu if routed))
        record = children[group_sites[group]]
        start = model.new_int_var(record["ready"], horizon, f"start_{group}")
        late = model.new_int_var(0, horizon, f"delay_{group}")
        duration = record["duration"]
        intervals.append(model.new_optional_fixed_size_interval_var(start, duration, bank, f"lease_{group}"))
        model.add(late >= start + duration - record["due"]).only_enforce_if(bank)
        model.add(late == 0).only_enforce_if(~bank)
        delays.append(late)
    model.add_no_overlap(intervals)
    if hard:
        model.add(sum(delays) == 0)
    pressure = model.new_int_var(0, capacity_bound, "pressure")
    for e, capacity in (SLOT_LIMITS | {"lanes": SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]}).items():
        if e in work and e != "valu":
            model.add(work[e] <= pressure * capacity)
    penalty = capacity_bound + VLEN * horizon * len(groups) + 1
    model.minimize(penalty * pressure + work["lanes"] + VLEN * sum(delays))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = SEARCH_BUDGET
    status = solver.solve(model)
    result = {"status": solver.status_name(status), "deterministic_time": solver.response_proto.deterministic_time}
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return result
    matched = {
        group: next((form, routed) for form, routed, literal in menu if solver.boolean_value(literal))
        for group, menu in decisions.items()
    }
    return result | {
        "pressure": solver.value(pressure),
        "work": {e: solver.value(expression) for e, expression in work.items()},
        "cohort": next(mode for mode, guard in guards.items() if solver.boolean_value(guard)),
        "forms": [(site, matched[site[-1]][0]) for site in addresses],
        "routes": [site for site in children if matched[site[-1]][1]],
    }


def choose_joint(options, fallback, *, score=None):
    """Compose whole native components, then retain the fastest valid greedy trial."""
    import scheduler_rs

    report = {"selected": "ordinary", "ranked": [], "placed": [], "refused": []}
    if not (
        options["packet_levels"] == 3 and options["packet_address_reuse_prefix"] and options["shallow_packet_groups"]
    ):
        return with_receipt(fallback, report), report

    options_base = with_metadata(options, transform=[t for t in options["transform"] if t != "packet-address-mixed"])
    scratch_errors = (scheduler_rs.ScratchBudgetExceeded, scheduler_rs.ScratchAllocationFailed)
    candidates = []
    with TemporaryDirectory(prefix="joint-packet-portfolio-") as scratch:
        folder = Path(scratch)
        tape, source, stats = place(fallback, folder)
        ordinary = score(tape["instrs"]) if score is not None else stats["cycles"]
        report["ordinary"] = ordinary
        discovered = dict(options_base, packet_grandchild_cpsat_choice=True, packet_grandchild_cpsat_seed_bounded=False)
        try:
            if options["cached_pair_high"] != fallback["cached_pair_high"]:
                tape, source, _ = place(options, folder)
            _, discovered, stats = place(discovered, folder, emit_only=True)
            native_choice = discovered["packet_bank_selection"]
            report["child_discovery_time"] = native_choice["deterministic_time"]
            eligible = {tuple(site) for row in native_choice["portfolio"] for site in row["child_sites"]}
            children = child_windows(tape, source, eligible)
            _, source, _ = place(options_base, folder, emit_only=True)
            addresses = covers(source)
            groups = {site[-1] for site in addresses}
            child_groups = {site[-1] for site in children}
            if (
                not groups
                or len(groups) != len(addresses)
                or len(child_groups) != len(children)
                or groups != child_groups
            ):
                raise ValueError("requires one early cover and one independently matched child route per group")
            rows = catalogue(options_base, addresses, children, folder, report["refused"])
            report["catalogue_priced"] = len(rows)
            if any("duration" not in record for record in children.values()):
                raise ValueError("dedicated child shape lacked its proved scalar STORE and reload cohort")
        except (*scratch_errors, KeyError, ValueError) as error:
            report["refused"].append({"reason": str(error)})
            return with_receipt(fallback, report), report
        seen = set()
        for hard, require_fma in product((True, False), (False, True)):
            payload = dict(
                addresses=list(addresses.items()),
                children=list(children.items()),
                rows=rows,
                hard=hard,
                require_fma=require_fma,
            )
            label = f"{'hard' if hard else 'soft'}/{'fma' if require_fma else 'open'}"
            try:
                solved = subprocess.run(
                    [sys.executable, "-m", __name__, "--project"],
                    input=json.dumps(payload),
                    cwd=Path(__file__).resolve().parents[1],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                choice = json.loads(solved.stdout)
            except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as error:
                report["refused"].append({"label": label, "budget": SEARCH_BUDGET, "reason": str(error)})
                continue
            report["ranked"].append({"label": label, "budget": SEARCH_BUDGET} | choice)
            if "cohort" not in choice:
                continue
            forms = {tuple(site): arm for site, arm in choice["forms"]}
            routes = [tuple(site) for site in choice["routes"]]
            muxes = tuple(choice["cohort"])
            identity = tuple(sorted(forms.items())), tuple(routes), muxes
            if identity in seen:
                continue
            seen.add(identity)
            chosen = mux_options(assignment(options_base, forms, routes), muxes)
            placements = [(label, chosen)]
            if muxes:
                placements.append(
                    (
                        label + "/late",
                        with_metadata(
                            chosen,
                            greedy_justify=10,
                            greedy_split_shift=True,
                            greedy_split_justify_only=True,
                            cpsat_split_shift_hint=True,
                            greedy_shift_policy="reserve",
                            greedy_flow_priority="chain-first",
                            greedy_alu_priority="native-first",
                        ),
                    )
                )
            for name, variant in placements:
                try:
                    tape, _, stats = place(variant, folder)
                    if stats["budget_exceeded"]:
                        raise ValueError("native placement exceeds the scratch budget")
                    if muxes and not dict(stats["transform_sites"]).get("parallel-mux-fma"):
                        raise ValueError("selected mux cohort was not applied")
                    scored = score(tape["instrs"]) if score is not None else stats["cycles"]
                except (*scratch_errors, OSError, ValueError) as error:
                    report["refused"].append({"label": name, "reason": str(error)})
                    continue
                issues = Counter(e for bundle in tape["instrs"] for e, slots in bundle.items() for _ in slots)
                report["placed"].append(
                    {
                        "label": name,
                        "cycles": stats["cycles"],
                        "selection_cycles": scored,
                        "peak": stats["peak_live"],
                        "work": cost(issues),
                        "justification": stats["greedy_justify_summary"],
                    }
                )
                candidates.append((scored, name, variant))
    recorded = report.get("child_discovery_time", 0) + sum(row["deterministic_time"] for row in report["ranked"])
    if any("budget" in row for row in report["refused"]):
        report["recorded_deterministic_time"] = recorded
        report["total_deterministic_time"] = None
    else:
        report["total_deterministic_time"] = recorded
    winner = min(candidates, default=None, key=lambda row: row[0])
    if winner and winner[0] < report["ordinary"]:
        _, report["selected"], fallback = winner
    return with_receipt(fallback, report), report


if __name__ == "__main__" and sys.argv[1:] == ["--project"]:
    print(json.dumps(project(**json.load(sys.stdin))))
