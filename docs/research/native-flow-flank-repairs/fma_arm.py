"""Build the source-exact H882 flank with one FMA and its shared producer."""

from collections import Counter
from hashlib import sha256

from ortools.sat import cp_model_pb2

from choice_groups import choice_groups
from endpoint import objective_cap, require
from optimizer import linear
from prefix import task_list
from scripts.research.cpsat_schedule_crossover import enabled, makespan_objective, verify_assignment
from startup_compare import unique_variable

SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
QUERY_SHA = "dfc32586f0a8e97aa7880781be412378683d7bd75fef71019e8eb90c2757ced6"
ARITHMETIC = {"cumul_alu", "cumul_valu"}


def fma_modes(model, jobs):
    """Recognize positive VALU choices, exact producer ORs, and clock-lag aliases."""
    optional = Counter(g for engine, _, g in jobs if engine == "cumul_valu" and g is not None and g >= 0)
    require(len(optional) == 323 and set(optional.values()) == {1}, "wrong optional VALU population")
    fmas = {g for g in optional if model.variables[g].name.startswith("select_choice_")}
    producers = set(optional) - fmas
    aliases = {i for i, v in enumerate(model.variables) if v.name.startswith("select_fma_extra_")}
    require((len(fmas), len(producers), len(aliases)) == (256, 67, 256), "wrong mutable mode population")
    require(not (set(optional) & aliases), "FMA clock aliases overlap optional VALU modes")

    groups = choice_groups(model, optional)
    require(set(groups) == producers and set().union(*groups.values()) == fmas, "wrong source producer ORs")
    alias_pairs = set()
    for row in model.constraints:
        if row.enforcement_literal or not row.HasField("linear"):
            continue
        equality = row.linear
        if len(equality.vars) != 2 or sorted(equality.coeffs) != [-1, 1] or list(equality.domain) != [0, 0]:
            continue
        left, right = equality.vars
        if left in aliases:
            left, right = right, left
        if left in fmas and right in aliases:
            alias_pairs.add((left, right))
    require(
        len(alias_pairs) == len(fmas)
        and {fma for fma, _ in alias_pairs} == fmas
        and {alias for _, alias in alias_pairs} == aliases
        and all(list(model.variables[i].domain) == [0, 1] for i in aliases),
        "FMA clock aliases lack source Boolean equivalences",
    )
    # The disjoint producer ORs and the alias equalities imply that choosing
    # exactly one FMA turns on exactly its own producer and its own alias.
    return fmas, producers, aliases


def build_fma(raw: bytes, donor905: list[int]) -> tuple[cp_model_pb2.CpModelProto, dict]:
    """Validate both full donors and construct the exact recorded flank query."""
    require(sha256(raw).hexdigest() == SOURCE_SHA, "wrong native source digest")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    makespan = makespan_objective(model)
    shifts = unique_variable(model, "total_shifted_ops")
    verify_assignment(model, donor905)
    require(donor905[makespan] == 883 and donor905[shifts] == 905, "expected the full S905 donor")

    donor = donor905.copy()
    for name in ("shift_13", "shift_15"):
        bit = unique_variable(model, name)
        require(list(model.variables[bit].domain) == [0, 1] and donor[bit] == 0, "unexpected donor shift")
        donor[bit] = 1
    donor[shifts] += 2
    verify_assignment(model, donor)
    require(donor[makespan] == 883 and donor[shifts] == 907, "expected a full S907 donor")

    jobs = task_list(model)
    fmas, producers, aliases = fma_modes(model, jobs)
    mutable = fmas | producers | aliases
    require(all(donor[i] == 0 for i in mutable), "S907 donor has an active optional VALU mode")

    model.ClearField("solution_hint")
    objective_cap(model, 882)
    model.ClearField("objective")
    for i, variable in enumerate(model.variables):
        if list(variable.domain) == [0, 1] and i not in mutable:
            variable.domain[:] = [donor[i], donor[i]]
    linear(model, "choose_one_fma", [(i, 1) for i in sorted(fmas)], 1, 1)

    frozen = {}
    early = set()
    for engine, clock, guard in jobs:
        if engine not in ARITHMETIC or (guard is not None and not enabled([guard], donor)):
            continue
        require(guard is None or max(guard, ~guard) not in mutable, "mutable mode displaces donor arithmetic")
        if donor[clock] >= 151:
            frozen[clock] = donor[clock] - 1
        else:
            early.add(clock)
    require(not (frozen.keys() & early), "arithmetic clock crosses the frame boundary")
    # Preserve original resource traversal order for the archived protocol.
    for clock, date in frozen.items():
        linear(model, "suffix", [(clock, 1)], date, date)
    for clock in sorted(early):
        linear(model, "early", [(clock, 1)], 0, 149)

    digest = sha256(model.SerializeToString(deterministic=True)).hexdigest()
    require(digest == QUERY_SHA, "FMA flank differs from the recorded full query")
    census = {
        "query_sha256": digest,
        "frozen_arithmetic": len(frozen),
        "earlier_arithmetic": len(early),
        "donor_shifts": donor[shifts],
        "donor_makespan": donor[makespan],
        "fma_choices": len(fmas),
        "producer_choices": len(producers),
        "alias_choices": len(aliases),
        "required_optional_vectors": 2,
    }
    return model, census
