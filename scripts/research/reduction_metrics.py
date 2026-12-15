"""Measure the declared decision domains in an exported scheduling CpModelProto.

Names are the scheduler's convention (op_times.rs, alt_groups.rs and the
vector constant modules). They serve only for reporting. No names or measures
here justify a model change.
"""

from __future__ import annotations

import math
import re

# Count implementation literals, including each arm in a one-hot encoding.
# Exclude derived presence, read-end, completion and tie-breaker variables.
_CHOICES = {
    "shift": r"shift_\d+",
    "select": r"select_choice_\d+",
    "const": r"const_choice_(?:\d+|enc_\d+_\d+)",
    "eliminate_vb": r"eliminate_vb_\d+",
    "alt": r"alt_\d+_\d+",
    "vector_const": r"vc_alt_\d+",
    "vector_operand": r"vc_read_\d+_\d+_\d+",
    "splat": r"vc_splat_\d+",
    "splat_lane": r"vc_splat_(?:load|flow)_\d+_\d+",
}
_CLOCKS = {
    "issue": r"c\d+",
    "lane": r"alu_c\d+_\d+",
    "cse": r"cse_sub_cycle_\d+",
    "splat_lane": r"vc_splat_cycle_\d+_\d+",
}


def _pattern(families):
    return re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in families.items()))


_CHOICE = _pattern(_CHOICES)
_CLOCK = _pattern(_CLOCKS)


def _summary(widths):
    return {
        "count": len(widths),
        "free": sum(w > 1 for w in widths),
        "values": sum(widths),
        "max_width": max(widths, default=0),
        "bits": math.fsum(math.log2(w) for w in widths),
    }


def _activity(proto, guards):
    """Evaluate the conjunction of signed enforcement literals on variable domains."""
    undecided = set()
    for lit in guards:
        domain = proto.variables[lit if lit >= 0 else ~lit].domain
        if domain[0] == domain[-1]:
            if domain[0] != int(lit >= 0):
                return "inactive"
        elif ~lit in undecided:
            return "inactive"
        else:
            undecided.add(lit)
    return "optional" if undecided else "active"


def measure(proto) -> dict:
    """Return JSON-ready marginal counts for an exported or domain-tightened model.

    A free literal has both Boolean values in its domain. No constraints are
    propagated here, even unit fixes. Clock widths count values across all
    disjoint domain intervals. The choice_bits proxy includes optional and
    inactive clocks, ignores correlations and gives no symmetry credit. See
    lane_by_shift to separate inactive auxiliary clocks from the live ones.
    """
    free = dict.fromkeys(_CHOICES, 0)
    clocks = {name: [] for name in _CLOCKS}
    shifts = {}
    lanes = []
    free_booleans = 0
    for var in proto.variables:
        domain = var.domain
        if domain[0] == 0 and domain[-1] == 1:
            free_booleans += 1
            if choice := _CHOICE.fullmatch(var.name):
                free[choice.lastgroup] += 1
        if shift := re.fullmatch(r"shift_(\d+)", var.name):
            shifts[shift[1]] = "optional" if domain[0] != domain[-1] else ("active" if domain[0] else "inactive")
        if clock := _CLOCK.fullmatch(var.name):
            width = sum(hi - lo + 1 for lo, hi in zip(domain[::2], domain[1::2]))
            clocks[clock.lastgroup].append(width)
            if clock.lastgroup == "lane":
                lanes.append((var.name.removeprefix("alu_c").partition("_")[0], width))

    intervals = dict.fromkeys(("active", "optional", "inactive"), 0)
    for row in proto.constraints:
        if row.WhichOneof("constraint") == "interval":
            intervals[_activity(proto, row.enforcement_literal)] += 1
    by_shift = {state: [] for state in (*intervals, "unknown")}
    for op, width in lanes:
        by_shift[shifts.get(op, "unknown")].append(width)

    summaries = {name: _summary(widths) for name, widths in clocks.items()}
    return {
        "variables": len(proto.variables),
        "constraints": len(proto.constraints),
        "free_booleans": free_booleans,
        "free_choices": sum(free.values()),
        "free_by_family": free,
        **summaries,
        "lane_by_shift": {state: _summary(widths) for state, widths in by_shift.items()},
        "choice_bits": sum(free.values()) + math.fsum(s["bits"] for s in summaries.values()),
        "intervals": intervals,
    }
