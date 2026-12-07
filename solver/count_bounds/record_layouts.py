"""Discover and compare native index-backed subtree records."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory

from .record_region import place_relative_records, place_signed_product_records
from .providers import Port, Problem, Provider, Setup, Work, solve


@dataclass(frozen=True)
class LayoutCandidate:
    name: str
    records: tuple
    outputs: tuple[Port, ...]
    work: Work
    setup_work: Work = Work()

    @property
    def ready(self):
        physical = [
            {key: value for key, value in r.items() if key not in ("lookup", "shared_users")} for r in self.records
        ]
        signature = json.dumps(physical, sort_keys=True, separators=(",", ":"))
        return Port(f"input-records:{signature}", "input-memory-lease")

    @property
    def anchor(self):
        four = any((record.get("anchor") or {}).get("per_descendant") for record in self.records)
        return Port(f"{self.ready.key}:anchor", "four-addresses-per-item" if four else "scalar-address-per-item")


def _visited_accesses(schedule):
    groups = schedule["run_options"]["batch_size"] // 8
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    crossings = defaultdict(set)
    for op in ops.values():
        consumer = op.get("region", {})
        group = consumer.get("group")
        if group is None or consumer["kind"] not in ("node_xor", "hash"):
            continue
        visit = (consumer["round"], consumer["depth"])
        for dep in op["dep_ids"]:
            source = ops[dep].get("region", {})
            if source.get("kind", "").startswith("tree_access:") and (
                source.get("round"),
                source.get("depth"),
                source.get("group"),
            ) == (*visit, group):
                crossings[visit].add(group)
                break
    return {visit for visit, readers in crossings.items() if len(readers) == groups}


def discover(schedule, *, allow_value_lease=False):
    """Discover full-group two-parent/two-child shapes from real access and use regions."""
    visits = _visited_accesses(schedule)
    opts = schedule["run_options"]
    batch, height = opts["batch_size"], opts["forest_height"]
    found = []
    for rnd, depth in sorted(visits):
        if depth < 3 or depth + 3 > height:
            continue
        if any((rnd + delta, depth + delta) not in visits for delta in range(1, 4)):
            continue
        if any(plans(depth, batch, allow_value_lease=allow_value_lease)):
            found.append(depth)
    return tuple(dict.fromkeys(found))


def plans(depth, batch_size=None, *, allow_value_lease=False):
    """Equivalent payloads using independent physical layout and coordinate choices."""
    for storage, lookup in (("packed", "mirrored"), ("anchored", "mirrored"), ("anchored", "anchor")):
        first = {"depth": depth, "offset": 0, "fields": [0, 1, 2]}
        stride = 3
        if storage == "anchored":
            first["anchor"] = {"field": 3, "target_depth": depth + 2}
            stride = 4
        second = {"depth": depth + 2, "offset": stride << depth, "fields": [2, 0, 1], "lookup": lookup}
        if batch_size is not None:
            extent = second["offset"] + (3 << second["depth"])
            if extent > (2 if allow_value_lease else 1) * batch_size:
                continue
            # Prefer the narrower lease. If its final vector would overhang,
            # consume the same fields from the rightmost lanes of the load.
            if extent > batch_size:
                second["lease_values"] = True
            if extent + 5 > (2 * batch_size if second.get("lease_values") else batch_size):
                second["lookbehind"] = True
            if (stride << depth) + (8 - stride) > batch_size:
                first["lease_values"] = True
        yield f"{storage}/{lookup}", (first, second)


ENGINES = ("alu", "valu", "load", "store", "flow")


def _work(ops):
    counts = Counter(op["engine"] for op in ops)
    return Work(**{engine: counts[engine] for engine in ENGINES})


def build_problem(baseline, layouts):
    """Expose physical storage and lookup as compatible exact-cover alternatives."""
    demanded = baseline.outputs
    providers = [Provider(baseline.name, (), demanded, baseline.work)]
    storage = defaultdict(list)
    for candidate in layouts:
        if candidate.outputs != demanded:
            raise ValueError("record materializer changes logical access use sites")
        storage[candidate.ready].append(candidate)

    setups = []
    for ready, variants in storage.items():
        # Native first-use constant sharing can move costs between phases. Share
        # only the common measured work and charge any remainder to the recipe.
        common = {engine: min(getattr(v.setup_work, engine) for v in variants) for engine in ENGINES}
        setups.append(Setup(ready.key, Work(**common)))
        physical = variants[0]
        has_anchor = any(r.get("anchor") for r in physical.records)
        outputs = (ready, physical.anchor) if has_anchor else (ready,)
        providers.append(Provider(ready.key, (), outputs, Work(), (ready.key,)))
        for candidate in variants:
            uses_anchor = any(r.get("lookup") == "anchor" for r in candidate.records)
            inputs = (ready, candidate.anchor) if uses_anchor else (ready,)
            remainder = Work(**{engine: getattr(candidate.work, engine) - common[engine] for engine in ENGINES})
            providers.append(Provider(candidate.name, inputs, demanded, remainder))
    return Problem((), demanded, tuple(providers), (baseline.name,), tuple(setups))


def verify_shape(graph, records):
    """Require the native SSA to connect staged index writes to each lookup."""
    if not records:
        return
    ops = graph["ssa_ops"]
    stores = {
        op["id"] for op in ops if op["opcode"] == "vstore" and (op.get("source_info") or {}).get("phase") == "load_data"
    }
    producers = {r["depth"]: r.get("users") for r in records}
    producers.update(
        {
            r["depth"] + 2: r["shared_users"] if r.get("shared_users") is not None else r.get("users")
            for r in records
            if r.get("shared") and r.get("shared_users") != []
        }
    )
    visits = {(rnd, d) for rnd, d in _visited_accesses(graph) if d in producers}
    lookups = {
        (r["round"], r["depth"], r["group"])
        for op in ops
        if op["opcode"] == "vload"
        and (r := op.get("region", {})).get("group") is not None
        and any(e["kind"] == "raw" and e["source"] in stores for e in op.get("mem_deps", ()))
    }
    # A terminal incomplete pair doesn't use its record and needs no producer.
    rounds = graph["run_options"]["rounds"]
    groups = graph["run_options"]["batch_size"] // 8
    expected = {
        (rnd, d, group)
        for rnd, d in visits
        if rnd + 1 < rounds
        for group in (range(groups) if producers[d] is None else producers[d])
    }
    if {d for _, d, _ in expected} != producers.keys() or not expected <= lookups:
        raise ValueError("record comparison is missing a native producer-to-consumer edge")


def unplaced_schedule(options, records, path):
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import build_tick_tock_kernel_ssa

    kwargs = args_to_build_kwargs(**(options | {"packet_records": list(records), "output_json": str(path)}))
    build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))
    return json.loads(path.read_text())


def check_options(options):
    if any(
        options.get(name)
        for name in ("packet_records", "packet_groups", "shallow_packet_groups", "deep_pointer_prefix")
    ):
        raise ValueError("record discovery expects unleased index storage")
    if options.get("index_form") != "mirrored" or options.get("values_only") is not True:
        raise ValueError("record discovery requires mirrored values-only emission")


def propose(options, *, depth_filter=None, verified_layouts=None):
    """Return Stage 1 problems and native recipes from unplaced compiler SSA."""
    from kernel_build_args import args_to_build_kwargs

    check_options(options)
    resolved = args_to_build_kwargs(**options)
    # Destination IDs are specific to a preexisting SSA graph. The caller
    # retains that incumbent and can ask the address producer to discover
    # new sites after selecting records.
    if resolved.get("address_forms"):
        return {}
    allow_value_lease = not resolved.get("transform")

    with TemporaryDirectory(prefix="ape-record-covers-") as scratch:
        path = Path(scratch) / "graph.json"

        def analyze(records):
            return unplaced_schedule(options, records, path)

        plain = analyze(())
        baseline_visits = _visited_accesses(plain)
        candidates = {}
        custom = verified_layouts or {}
        discovered = set(discover(plain, allow_value_lease=allow_value_lease))
        depths = discovered | custom.keys()
        for depth in sorted(depths):
            if depth_filter is not None and depth != depth_filter:
                continue
            visits = sorted((rnd, d) for rnd, d in baseline_visits if depth <= d <= depth + 3)
            outputs = tuple(Port(f"hash-input:{rnd}", "deferred-c5-u32-batch") for rnd, _ in visits)
            baseline = LayoutCandidate("native", (), outputs, _work(plain["ssa_ops"]))
            layouts = []
            variants = list(plans(depth, plain["run_options"]["batch_size"], allow_value_lease=allow_value_lease))
            # The mirrored index update provides both path bits. Rebuild setup
            # and all readers together in the same exclusive index lease.
            if (
                depth in discovered
                and not any(resolved.get(key) for key in ("packet_address_reuse_prefix", "encoded_gather_depth"))
                and resolved.get("deep_pointer_mode") in (None, "off")
            ):
                region = place_relative_records(1 << depth, 3, 3, plain["run_options"]["batch_size"])
                if region is not None:
                    parent = {"depth": depth, "offset": region.origin, "fields": [0, 1, 2], "stride": region.stride}
                    child = {
                        "depth": depth + 2,
                        "offset": 0,
                        "fields": [2, 0, 1],
                        "bilinear": {
                            "strides": list(region.steps),
                            "source_offset": region.origin,
                            "source_stride": region.stride,
                        },
                    }
                    variants.append(("relative/parent-cursor", (parent, child)))
                product = place_signed_product_records(1 << depth, 3, 3, plain["run_options"]["batch_size"])
                if product is not None:
                    placement = {"pitch": product.pitch, "strides": list(product.parent_steps)}
                    parent = {
                        "depth": depth,
                        "offset": product.origin,
                        "fields": [0, 1, 2],
                        "signed_product": placement,
                    }
                    child = {
                        "depth": depth + 2,
                        "offset": 0,
                        "fields": [2, 0, 1],
                        "bilinear": {
                            "strides": list(product.child_steps),
                            "source_offset": product.origin,
                            "source_stride": 3,
                            "source_signed_product": placement,
                        },
                    }
                    variants.append(("signed-product/parent-cursor", (parent, child)))
            names = {"native", *(name for name, _ in variants)}
            for name, recipe in custom.get(depth, {}).items():
                records = tuple(recipe["packet_records"])
                if name in names:
                    raise ValueError(f"duplicate record recipe {name!r}")
                if allow_value_lease or not any(r.get("lease_values") for r in records):
                    variants.append((name, records))
            for name, records in variants:
                try:
                    graph = analyze(records)
                except ValueError:
                    # A speculative relative layout may be incompatible with
                    # other native options. Keep all prior legal alternatives.
                    if name in ("relative/parent-cursor", "signed-product/parent-cursor"):
                        continue
                    raise
                if not set(visits) <= _visited_accesses(graph):
                    raise ValueError("record materializer changes the logical access use sites")
                verify_shape(graph, records)
                setup_work = _work(
                    op for op in graph["ssa_ops"] if (op.get("source_info") or {}).get("phase") == "load_data"
                )
                layouts.append(LayoutCandidate(name, records, outputs, _work(graph["ssa_ops"]), setup_work))
            candidates[depth] = (
                build_problem(baseline, layouts),
                {candidate.name: {"packet_records": list(candidate.records)} for candidate in (baseline, *layouts)},
            )
        return candidates


def choose(problem, *, tie_limit=8):
    """Solve in a separate process from the native scheduler's OR-Tools."""
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        return pool.apply(solve, (problem,), {"tie_limit": tie_limit})


def recipe_for(cover, recipes):
    matches = [name for name in cover if name in recipes]
    if len(matches) != 1:
        raise ValueError("expected one complete record recipe")
    return recipes[matches[0]]


def shared_user_problem(legacy, descendant):
    """Rank per-group lookups using two unplaced graphs for the same shared row.

    Endpoint group counts price independent lookup proposals. Common work is
    counted once. Shared transforms and scheduling can change counts, so the
    result is a ranking and must be rebuilt and replayed before admission.
    """
    shape = legacy["run_options"]
    if descendant["run_options"] != shape:
        raise ValueError("shared user endpoints must have the same native shape")
    groups = shape["batch_size"] // 8

    def split(graph):
        grouped = defaultdict(list)
        for op in graph["ssa_ops"]:
            region = op.get("region", {})
            source = op.get("source_info") or {}
            grouped[region.get("group", source.get("group"))].append(op)
        return {group: _work(ops) for group, ops in grouped.items()}

    endpoints = {"legacy": split(legacy), "descendant": split(descendant)}
    ports = tuple(Port(f"shared-hash-input:{group}", "deferred-c5-u32-vector") for group in range(groups))
    ready = Port("shared-record", "input-memory-lease")
    common = {engine: min(getattr(grouped[None], engine) for grouped in endpoints.values()) for engine in ENGINES}
    providers = [Provider(ready.key, (), (ready,), Work(), (ready.key,))]
    baseline = [ready.key]
    for group, port in enumerate(ports):
        for arm, counts in endpoints.items():
            provider_id = f"{arm}:{group}"
            providers.append(Provider(provider_id, (ready,), (port,), counts[group]))
            if arm == "legacy":
                baseline.append(provider_id)
    return Problem((), ports, tuple(providers), tuple(baseline), (Setup(ready.key, Work(**common)),))


def apply_shared_users(cover, recipe):
    """Materialize the descendant users selected by a shared-user cover."""
    if sum(bool(record.get("shared")) for record in recipe["packet_records"]) != 1:
        raise ValueError("shared-user cover must name exactly one shared record")
    users = sorted(int(name.split(":")[1]) for name in cover if name.startswith("descendant:"))
    return {
        "packet_records": [
            record | {"shared_users": users} if record.get("shared") else record for record in recipe["packet_records"]
        ]
    }
