"""Measured CP-SAT search over compiler memory policies and packet coverage."""

from dataclasses import dataclass
import multiprocessing

from scripts.emission_packet_choice import measure
from scripts.emission_tree_prefixes import AXES, _options as prefix_options, propose
from solver.emission_plan import round_depth


REWRITES = ("early-branch-bit", "memory-forward", "fused-load-window", "coalesce-loads")
TERMINALS = ("memory-bank-select", "memory-bank-select-force-one",
             "route-lanes-scratch-one", "route-lanes-bank-one")
PACKET_MODES = ("packet_levels", "packet_layout", "packet_third_level_groups")


def seed_memory_options(plan, defaults, rules):
    """Read memory settings using the explicit plan fields before recorded options."""
    if not isinstance(plan, dict):
        return {}
    recorded = plan.get("build_options", {})
    selected = {}
    for name in (*PACKET_MODES, "transform"):
        if name not in plan and name not in recorded:
            continue
        value = plan[name] if name in plan else recorded[name]
        if name not in defaults:
            raise ValueError(f"refine seed option {name} is unavailable in this compiler")
        if name == "transform" and value is not None:
            if not isinstance(value, list) or any(rule not in rules for rule in value):
                raise ValueError("refine seed contains a transform unavailable in this compiler")
            if "tree-access" in value:
                raise ValueError("refine uses emission access rows, which cannot be combined with tree-access")
        selected[name] = value
    return selected


@dataclass(frozen=True)
class MemoryChoices:
    """Each rule and packet mode is an independent Boolean, encoded as 0/group count.

    This shares the prefix scorer's normalized coverage and pair-interaction features.
    A separate integer represents how many deep groups reuse the third level.
    """
    groups: int
    visits: int
    rules: tuple[str, ...]
    packet_modes: bool

    @property
    def prefix_count(self):
        return 2 + self.visits

    @property
    def size(self):
        return self.prefix_count + len(self.rules) + 3 * self.packet_modes

    def is_binary(self, axis):
        return axis >= self.prefix_count and (not self.packet_modes or axis != self.size - 1)

    def encode(self, options):
        deep = options.get("packet_groups", 0)
        shallow = options.get("shallow_packet_groups") or [0] * self.visits
        transforms = options.get("transform") or []
        point = (deep, options.get("raw_root_groups", 0), *shallow,
                 *(self.groups * (rule in transforms) for rule in self.rules))
        if self.packet_modes:
            levels = options.get("packet_levels", 2)
            layout = options.get("packet_layout", "packed")
            third = options.get("packet_third_level_groups")
            if (levels not in (2, 3) or layout not in ("packed", "aligned") or
                    third is not None and (levels != 3 or type(third) is not int or not 0 <= third <= self.groups)):
                raise ValueError("refine seed packet layout or third-level prefix is invalid")
            point += (self.groups * (levels == 3), self.groups * (layout == "aligned"),
                      (deep if third is None else min(third, deep)) if levels == 3 else 0)
        if len(shallow) != self.visits or any(type(v) is not int or not 0 <= v <= self.groups for v in point):
            raise ValueError("refine seed prefixes must match the visits and fit the batch")
        return point

    def decode(self, point, fixed_transforms=()):
        opts = prefix_options(point[:self.prefix_count])
        if self.rules:
            chosen = [rule for rule, selected in zip(self.rules, point[self.prefix_count:]) if selected]
            opts["transform"] = [*fixed_transforms, *chosen] or None
        if self.packet_modes:
            levels, aligned, third = point[-3:]
            opts.update(packet_levels=3 if levels else 2, packet_layout="aligned" if aligned else "packed",
                        packet_third_level_groups=third if levels else None)
        return opts

    def constrain(self, model, counts):
        groups = self.groups
        for i in range(self.prefix_count, self.size):
            if self.is_binary(i):
                model.AddAllowedAssignments([counts[i]], [(0,), (groups,)])
        terminal = [count for rule, count in zip(self.rules, counts[self.prefix_count:]) if rule in TERMINALS]
        model.Add(sum(terminal) <= groups)
        if self.packet_modes:
            levels, aligned, third = counts[-3:]
            model.Add(third <= counts[0])
            model.Add(third <= levels)
            model.Add(levels <= groups * counts[0])
            model.Add(aligned <= groups * counts[0])
            # An aligned table has 32 records of eight words each. The
            # shallow table cannot fit after it in the 256-word index buffer.
            for shallow in counts[2:self.prefix_count]:
                model.Add(aligned + shallow <= groups)


def search(rows, options, budget, axes=AXES, forest_height=10):
    """Keep access rows fixed. The budget counts measured proposals beyond the seed."""
    from kernel_build_args import EMISSION_DEFAULTS, TRANSFORM_RULES

    # The pinned scheduler, memory layout and validation judge share this shape.
    if forest_height != 10 or len(rows) != 16 or any(len(row) != 32 for row in rows):
        raise ValueError("memory refinement requires the 10-height, 16-round, 256-lane benchmark")
    if type(budget) is not int or budget < 0 or not axes or set(axes) - set(AXES):
        raise ValueError("memory search needs a nonnegative budget and axes chosen from deep, root, shallow")
    groups = len(rows[0])
    visits = sum(round_depth(r, forest_height) == 4 for r in range(len(rows)))
    rules = tuple(rule for rule in (*REWRITES, *TERMINALS) if rule in TRANSFORM_RULES)
    memory = MemoryChoices(groups, visits, rules, all(key in EMISSION_DEFAULTS for key in PACKET_MODES))
    seed = memory.encode(options)
    fixed_transforms = [rule for rule in options.get("transform") or [] if rule not in rules]
    enabled = [i for i, axis in enumerate(("deep", "root", *["shallow"] * visits)) if axis in axes]
    enabled.extend(range(memory.prefix_count, memory.size))
    history = []

    def evaluate(point, trial, origin, prediction=None, status=None):
        score = measure(rows, trial, point[0])
        history.append({"point": list(point), "origin": origin, "build_options": trial,
                        **score, "predicted_cycles": prediction, "solver_status": status})
        print(f"memory {point} ({origin}): {score.get('simulator_cycles', 'over scratch budget')}", flush=True)

    evaluate(seed, options, "seed")
    if "simulator_cycles" not in history[0]:
        raise ValueError("memory seed exceeds the scratch budget")
    if budget:
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            for n in range(budget):
                strategy = ("pairs", "rank", "pairs", "local")[n % 4]
                proposal = pool.apply(propose, (seed, groups, history, enabled, strategy, memory))
                if proposal is None and strategy != "rank":
                    strategy = "rank"
                    proposal = pool.apply(propose, (seed, groups, history, enabled, strategy, memory))
                if proposal is None:
                    break
                point, prediction, status = proposal
                evaluate(point, options | memory.decode(point, fixed_transforms), f"cp_sat_{strategy}", prediction, status)

    winner = min((row for row in history if "simulator_cycles" in row), key=lambda row: row["simulator_cycles"])
    return winner["build_options"], {
        "seed_cycles": history[0]["simulator_cycles"], "best_cycles": winner["simulator_cycles"],
        "best_point": winner["point"], "axes": list(axes), "available_rules": list(rules),
        "packet_modes": memory.packet_modes, "proposals": history,
    }
