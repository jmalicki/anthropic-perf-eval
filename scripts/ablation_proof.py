"""Interpret proof fields from a single versioned native ablation record."""


def verified_bound(record, cycles=None):
    """Return the bound and its scope together; never borrow provenance from another record."""
    bound, scope = record.get("lb_cycles"), record.get("lb_scope")
    if record.get("lb_scope_version") != 1 or not scope or bound is None or (cycles is not None and bound > cycles):
        return None
    return bound, scope


def arm_proof(result):
    """Interpret a general-ablation arm in either nested or flattened archive form."""
    schedule = result.get("json_data") or result
    cycles = schedule.get("total_cycles", result.get("makespan"))
    bound = verified_bound(schedule, cycles)
    if result.get("return_code", 0) != 0:
        bound = None
    if result.get("makespan") is not None and result["makespan"] != cycles:
        bound = None
    status = result.get("solver_status", "?")
    if status == "OPTIMAL":
        if not bound or cycles is None or bound[0] != cycles:
            status = "PROOF UNVERIFIED"
        elif bound[1] != "emission":
            status = f"OPTIMAL (scope {bound[1]})"
    gap = result.get("optimality_gap") if bound and status != "PROOF UNVERIFIED" else None
    return status, bound, gap
