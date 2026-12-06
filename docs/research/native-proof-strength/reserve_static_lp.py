"""Transfer the five-tick shared-clock LP check to the independently emitted reserve."""

import argparse
from collections import defaultdict
from fractions import Fraction
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags, issues_with_consumer_deadlines
from cpsat_lab import build_boolean_lp, check_boolean_lp_bound, check_boolean_lp_point
from cpsat_lab._model import snapshot
from drain import drain_bound
from endpoint import WEIGHT, WEIGHTED_CAPACITY, objective_cap, read_model, require, tighten
from global_service import relative_bounds
from joint_flow import active, hint_values, replay
from prefix import project, task_list
from startup_choices import encoding_rows
from startup_compare import unique_variable
from startup_shared_clock_lp import cases as primary_cases
from startup_shared_clock_lp import discrepancies, shared_clock_rows, source_context as primary_context
from startup_static_lp import channels, reconstruct, replay_certificate, strengthen
from transfer_service import affine_work

HERE = Path(__file__).resolve().parent
SOURCE_SHA = "c1914ff723e6f5fee4d7458cd0f09577a02e7b16927b4e0cc3b05238b8fcb78a"
PRIMARY_SHARED_RECEIPT_SHA = "00f51219b915d3bc61021558d85f5c6e2bb1f99fa93ea28b976977e014961e6c"
# Independent reserve head proof from #564's merged transfer certificate.
TRANSFER_RECEIPT_SHA = "6b2613a16c0db75c2a21e9497305db925aab9846b264d8570dd5f5e054332444"
WIDTH = 5


def source_transfer_certificate(receipt, native_digest):
    require(sha256(receipt).hexdigest() == TRANSFER_RECEIPT_SHA, "unexpected versioned reserve transfer receipt")
    certificate = json.loads(receipt)["full_size"]["certificate"]
    require(native_digest == SOURCE_SHA == certificate["source_sha256"], "unexpected independently emitted reserve")
    return certificate


def source_context(raw):
    digest = sha256(raw).hexdigest()
    archive = source_transfer_certificate((HERE / "transfer-service-receipt.json").read_bytes(), digest)
    original = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(original)
    require(not replay(original, hint)["violations"], "reserve source hint failed full replay")
    proof = cp_model_pb2.CpModelProto.FromString(raw)
    goal = unique_variable(proof, "makespan")
    anchor = unique_variable(proof, "c1")
    shift = unique_variable(proof, "total_shifted_ops")
    booleans = {i for i, v in enumerate(proof.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(proof, booleans)
    _, _, absolute, _, _, ac = tighten(proof)
    absolute_issues = issues_with_consumer_deadlines(proof, booleans, absolute, ac)
    high, relative, ordinary, guarded, rc = relative_bounds(proof, goal)
    relative_issues = issues_with_consumer_deadlines(proof, booleans, relative, rc)
    drain = drain_bound(proof, high, relative, ordinary, guarded, rc)
    tail_width = drain["interval"][1] - drain["interval"][0]
    tail_upper = drain["three_clock_arithmetic_upper"]
    constant, coefficients = affine_work(absolute_issues, WEIGHT)
    for a, r in zip(absolute_issues, relative_issues, strict=True):
        if a.resource in WEIGHT:
            require((a.interval, a.start, a.guard) == (r.interval, r.start, r.guard), "unaligned source issues")
            require(a.release >= 0 and r.deadline < high, "arithmetic issue lies outside its horizon")
            if a.guard is not None and max(a.guard, ~a.guard) in coefficients:
                require(r.deadline < high - tail_width, "extra arithmetic work can reach the drain")
    require(
        not drain["conditional_exclusions"] and drain["required_arithmetic_lanes"] == constant,
        "reserve drain proof differs from the compulsory demand",
    )
    row = archive["rows"]["arithmetic"]
    require(
        row["source_work_constant"] == constant
        and {int(k): n for k, n in row["source_work_term_histogram"].items()}
        == {w: list(coefficients.values()).count(w) for w in set(coefficients.values())}
        and all(bit in booleans and cost > 0 for bit, cost in coefficients.items())
        and row["head"]["width"] == 3
        and row["head"]["status"] == "OPTIMAL"
        and row["tail"]["width"] == tail_width
        and row["tail"]["ceiling_source"] == "mandatory_store_owners"
        and row["tail"]["upper"] == tail_upper,
        "archived reserve arithmetic certificate differs",
    )
    rhs = constant + WEIGHTED_CAPACITY * (row["head"]["width"] + tail_width) - row["head"]["upper"] - tail_upper
    require(rhs == row["rhs"], "reserve total optional-work budget differs")
    context = {
        "native_source_sha256": digest,
        "work_constant": constant,
        "optional_coefficients": sorted(coefficients.items()),
        "diagnostic_head_width": WIDTH,
        "archived_head_width": row["head"]["width"],
        "archived_head_upper": row["head"]["upper"],
        "tail_width": tail_width,
        "tail_upper": tail_upper,
        "optional_work_row_rhs": rhs,
        "verified_native_hint": {"makespan": hint[goal], "load_tick": hint[anchor], "shifts": hint[shift]},
    }
    return original, proof, hint, anchor, coefficients, context


def projection(source, anchor, coefficients, context, horizon, min_load_tick):
    preflight = cp_model_pb2.CpModelProto()
    preflight.CopyFrom(source)
    preflight.variables[anchor].domain[0] = max(preflight.variables[anchor].domain[0], min_load_tick)
    objective_cap(preflight, horizon)
    _, _, bounds, ordinary, guarded, _ = tighten(preflight)
    tasks = task_list(preflight)
    symbols = {"tasks": tasks, "clock_bounds": bounds, "clock_count": len(source.variables)}
    model = project(preflight, bounds, ordinary, guarded, tasks, WIDTH, {}, artifacts=symbols)
    encoding_rows(preflight, model, symbols["guards"])
    require(coefficients.keys() <= symbols["guards"].keys(), "projection omitted a charged source choice")
    extra_work = sum(a * symbols["guards"][i] for i, a in sorted(coefficients.items()))
    model.add(extra_work <= WEIGHTED_CAPACITY * horizon - context["optional_work_row_rhs"])
    # Charge all actual arithmetic work in the first five ticks, including
    # optional VALU and optional scalar issues if they really issue here.
    startup_work = sum(WEIGHT.get(tasks[i][0], 0) * flag for (i, _), flag in symbols["issues"].items())
    model.maximize(startup_work - extra_work)
    boundary = (
        context["work_constant"] - WEIGHTED_CAPACITY * (horizon - WIDTH - context["tail_width"]) - context["tail_upper"]
    )
    return model, symbols, boundary


def projected_values(model, symbols, native):
    values = [None] * len(model.proto.variables)
    for (clock, tick), flag in symbols["thresholds"].items():
        values[flag.index] = int(native[clock] <= tick)
    for source, flag in symbols["guards"].items():
        values[flag.index] = native[source]
    for (task, tick), flag in symbols["issues"].items():
        _, clock, guard = symbols["tasks"][task]
        values[flag.index] = int(native[clock] == tick and (guard is None or active([guard], native)))
    require(all(v in (0, 1) for v in values), "incomplete projected assignment")
    return values


def projected_keys(symbols, names):
    keys = {}

    def bind(key, flag):
        require(key not in keys, f"ambiguous projected key {key}")
        keys[key] = flag.index

    for (clock, tick), flag in symbols["thresholds"].items():
        bind(("threshold", names[clock], tick), flag)
    for guard, flag in symbols["guards"].items():
        bind(("mode", names[guard]), flag)
    for (task, tick), flag in symbols["issues"].items():
        resource, clock, guard = symbols["tasks"][task]
        mode = None if guard is None else (names[max(guard, ~guard)], guard >= 0)
        bind(("issue", resource, names[clock], mode, tick), flag)
    return keys


def transfer_primary_assignment(shared, symbols, original, boundary):
    primary_raw = read_model(HERE / "native-control.pb.gz")
    primary, artifacts, _, witness, primary_names, metadata = reconstruct(primary_raw)
    primary_lp = build_boolean_lp(primary)
    require(check_boolean_lp_point(primary_lp, witness) == 146, "primary archived assignment differs")
    before = projected_keys(artifacts, primary_names)
    after = projected_keys(symbols, [v.name for v in original.variables])
    missing = after.keys() - before.keys()
    result = {
        "primary_native_sha256": metadata["native_source_sha256"],
        "primary_projection_sha256": primary_lp.source_sha256,
        "matched_reserve_coordinates": len(after) - len(missing),
        "unmatched_reserve_coordinates": len(missing),
    }
    if missing:
        if len(witness) != len(shared.proto.variables):
            result["status"] = "unmatched"
            return result
        # This is only a candidate supplied in target coordinate order. Its
        # validity depends on replay, without a claim of semantic alignment.
        result["candidate_source"] = "primary_bit_sequence_in_reserve_coordinate_order"
        values = witness
    else:
        result["candidate_source"] = "matched_projection_symbols"
        values = [None] * len(shared.proto.variables)
        for key, index in after.items():
            values[index] = witness[before[key]]
    require(all(v in (0, 1) for v in values), "incomplete transferred projection assignment")
    try:
        objective = check_boolean_lp_point(build_boolean_lp(shared), values)
    except ValueError as error:
        result.update(status="rejected", rejection=str(error))
        return result
    result.update(
        status="verified_integral_projection",
        objective=int(objective),
        reaches_threshold=objective >= boundary,
        assignment_hex=bytes(values).hex(),
    )
    return result


def case(original, source, anchor, coefficients, context, horizon, min_load_tick):
    base, symbols, boundary = projection(source, anchor, coefficients, context, horizon, min_load_tick)
    groups = channels(base, symbols, WIDTH)
    local = base.clone()
    local_rows = strengthen(local, groups, "joint")
    shared = local.clone()
    audit, equalities = shared_clock_rows(original, shared, symbols, groups)
    require(equalities and len(shared.proto.variables) == len(local.proto.variables), "unexpected shared-clock arms")
    report = {
        "horizon": horizon,
        "minimum_load_tick": min_load_tick,
        "required_net_service": boundary,
        "maximum_optional_weight": WEIGHTED_CAPACITY * horizon - context["optional_work_row_rhs"],
        "local_rows": local_rows,
        "shared_clock_families": audit,
        "shared_clock_rows": len(equalities),
        "local_model_sha256": sha256(snapshot(local)).hexdigest(),
        "shared_clock_model_sha256": sha256(snapshot(shared)).hexdigest(),
    }
    return local, shared, symbols, equalities, report


def replay_primary_lp_candidates(local, shared):
    data = (HERE / "startup-shared-clock-lp.json.gz").read_bytes()
    require(sha256(data).hexdigest() == PRIMARY_SHARED_RECEIPT_SHA, "unexpected primary shared-clock receipt")
    archive = json.loads(gzip.decompress(data))
    reference = next(x for x in archive["cases"] if x["minimum_load_tick"] == 3 and x["minimum_optional_choices"] == 0)
    raw = read_model(HERE / "native-control.pb.gz")
    _, _, primary_local, primary_shared, *_ = next(primary_cases(raw, ((3, 0),), primary_context(raw)))
    answer = {}
    for label, model, primary_model in (("local", local, primary_local), ("shared_clock", shared, primary_shared)):
        prior = reference["lp"][label]
        primary_lp = build_boolean_lp(primary_model)
        require(
            replay_certificate(primary_lp, prior) == Fraction(prior["exact_point_objective"]),
            "primary LP certificate failed replay",
        )
        lp = build_boolean_lp(model)
        item = {
            "reserve_projection_sha256": lp.source_sha256,
            "primary_projection_sha256": prior["source_sha256"],
            "primary_exact_objective": prior["exact_point_objective"],
        }
        # A vector in the correct coordinate order is only a candidate.
        # The exact checker certifies its use on the reserve coefficients.
        try:
            item["reserve_exact_point_objective"] = str(check_boolean_lp_point(lp, prior["point"]))
            item["reserve_point"] = prior["point"]
        except ValueError as error:
            item["reserve_point_rejection"] = str(error)
        transferable = defaultdict(Fraction)
        for row, weight in zip(primary_lp.rows, prior["bound_multipliers"], strict=True):
            transferable[row.coefficients, row.upper] += Fraction(weight)
        multipliers = [str(transferable.pop((row.coefficients, row.upper), 0)) for row in lp.rows]
        item["nonzero_reserve_multipliers"] = sum(value != "0" for value in multipliers)
        item["unmatched_nonzero_primary_row_signatures"] = sum(bool(value) for value in transferable.values())
        item["reserve_bound_multipliers"] = multipliers
        item["reserve_exact_upper"] = str(check_boolean_lp_bound(lp, multipliers))
        if "reserve_exact_point_objective" in item and item["reserve_exact_point_objective"] == item.get(
            "reserve_exact_upper"
        ):
            item["reserve_exact_optimum"] = item["reserve_exact_upper"]
        answer[label] = item
    return answer


def run(raw):
    original, source, hint, anchor, coefficients, context = source_context(raw)
    hint_info = context["verified_native_hint"]
    h_hint, l_hint = hint_info["makespan"], hint_info["load_tick"]
    require(h_hint == 884, "expected verified 884-cycle source hint")
    control_local, control_shared, control_symbols, _, control = case(
        original, source, anchor, coefficients, context, h_hint, l_hint
    )
    projected_hint = projected_values(control_shared, control_symbols, hint)
    hint_score = check_boolean_lp_point(build_boolean_lp(control_local), projected_hint)
    require(
        hint_score == check_boolean_lp_point(build_boolean_lp(control_shared), projected_hint)
        and hint_score >= control["required_net_service"],
        "the independently replayed source hint did not survive the control projection",
    )
    control["source_hint_net_service"] = int(hint_score)
    control["hint_projection_hex"] = bytes(projected_hint).hex()

    local, shared, target_symbols, _, target = case(original, source, anchor, coefficients, context, 882, 3)
    transfer = transfer_primary_assignment(shared, target_symbols, original, target["required_net_service"])
    if transfer["status"] == "verified_integral_projection":
        point = tuple(bytes.fromhex(transfer["assignment_hex"]))
        require(
            check_boolean_lp_point(build_boolean_lp(local), point) == transfer["objective"],
            "transferred integer witness rejected by the local baseline",
        )
    target["primary_assignment_transfer"] = transfer
    print("primary transfer", {k: v for k, v in transfer.items() if k != "assignment_hex"}, flush=True)
    borrowed_lp = replay_primary_lp_candidates(local, shared)
    target["primary_lp_certificate_replay"] = borrowed_lp
    gap = Fraction(borrowed_lp["local"]["reserve_exact_point_objective"]) - Fraction(
        borrowed_lp["shared_clock"]["reserve_exact_upper"]
    )
    require(gap > 0 and transfer.get("reaches_threshold") is True, "reserve transfer result changed")
    target["certified_minimum_lp_reduction"] = str(gap)
    print(
        "rational replay",
        json.dumps(
            {
                name: {k: v for k, v in arm.items() if k not in ("reserve_point", "reserve_bound_multipliers")}
                for name, arm in borrowed_lp.items()
            }
        ),
        flush=True,
    )
    summary = {"source": context, "verified_884_control": control, "target_882_delayed": target}
    print(
        json.dumps(
            {
                "source": {k: v for k, v in context.items() if k != "optional_coefficients"},
                "control": {
                    k: v for k, v in control.items() if k not in ("hint_projection_hex", "shared_clock_families")
                },
                "target": {
                    k: v
                    for k, v in target.items()
                    if k
                    not in ("shared_clock_families", "primary_assignment_transfer", "primary_lp_certificate_replay")
                },
            }
        ),
        flush=True,
    )

    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--check", action="store_true", help="rebuild and verify the supplied receipt")
    args = parser.parse_args()
    if not args.check:
        require(not args.output.exists(), "output exists")
    result = run(read_model(args.source))
    wire = (json.dumps(result, indent=2) + "\n").encode()
    if args.check:
        require(
            json.loads(gzip.decompress(args.output.read_bytes())) == json.loads(wire),
            "recorded reserve certificate differs",
        )
    else:
        with args.output.open("xb") as file:
            file.write(gzip.compress(wire, mtime=0))


if __name__ == "__main__":
    main()
