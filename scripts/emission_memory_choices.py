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
EARLY_RULE = "early-branch-bit"
EARLY_GROUPS = "early_branch_bit_groups"
ROUTE_RULES = ("route-lanes-scratch-one", "route-lanes-bank-one")
ROUTE_SITE = "route_lane_site"
PLAN_KEYS = (*PACKET_MODES, "transform", EARLY_GROUPS, ROUTE_SITE)


def seed_memory_options(plan, defaults, rules):
    """Read memory settings using the explicit plan fields before recorded options."""
    if not isinstance(plan, dict):
        return {}
    recorded = plan.get("build_options", {})
    selected = {}
    for name in PLAN_KEYS:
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
    early_rounds: int = 0
    route_sites: bool = False

    @property
    def prefix_count(self):
        return 2 + self.visits

    @property
    def early_start(self):
        return self.prefix_count + len(self.rules) + 3 * self.packet_modes

    @property
    def early_end(self):
        return self.early_start + self.early_rounds

    @property
    def size(self):
        return self.early_end + self.route_sites

    def route_candidates(self, history):
        if not self.route_sites:
            return []
        return sorted({(*row["point"][:-1], site)
                       for row in history if any(rule in ROUTE_RULES for rule in row["build_options"].get("transform") or [])
                       for site in row.get("route_lane_sites", []) if site > 0})

    def is_binary(self, axis):
        stop = self.early_start - self.packet_modes
        return self.prefix_count <= axis < stop

    def calibrations(self, seed):
        """One policy change with coverage and other policies held at the seed."""
        points = []
        for i, rule in enumerate(self.rules, self.prefix_count):
            point = list(seed)
            if rule in TERMINALS:
                for j, mode in enumerate(self.rules, self.prefix_count):
                    if mode in TERMINALS:
                        point[j] = 0
            point[i] = self.groups - seed[i]
            if self.route_sites:
                point[-1] = 0
            if point not in points:
                points.append(point)
        return points

    def constrain_mixed(self, model, counts):
        # The pinned shape always uses gathers at depths 8 through 10.
        # Probe a partial prefix in at least one corresponding producer round.
        partial = []
        for r in (7, 8, 9):
            i = self.early_start + r
            b = model.NewBoolVar(f"partial_early_{r}")
            model.Add(counts[i] > 0).OnlyEnforceIf(b)
            model.Add(counts[i] < self.groups).OnlyEnforceIf(b)
            partial.append(b)
        model.AddBoolOr(partial)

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
        if self.early_rounds:
            early = options.get(EARLY_GROUPS)
            if early is None:
                early = [self.groups if EARLY_RULE in transforms else 0] * self.early_rounds
            if not isinstance(early, (tuple, list)) or len(early) != self.early_rounds:
                raise ValueError("refine seed early branch-bit prefixes must match the round count")
            point += tuple(early)
        if len(shallow) != self.visits or any(type(v) is not int or not 0 <= v <= self.groups for v in point):
            raise ValueError("refine seed prefixes must match the visits and fit the batch")
        if self.route_sites:
            site = options.get(ROUTE_SITE)
            if site is not None and (type(site) is not int or site < 0 or not set(transforms) & set(ROUTE_RULES)):
                raise ValueError("refine seed route lane site requires a route-one rule and a nonnegative ordinal")
            point += (site or 0,)
        return point

    def decode(self, point, fixed_transforms=()):
        opts = prefix_options(point[:self.prefix_count])
        chosen = [rule for rule, selected in zip(self.rules, point[self.prefix_count:]) if selected]
        if self.early_rounds:
            early = list(point[self.early_start:self.early_end])
            opts[EARLY_GROUPS] = early if any(early) else None
            if any(early):
                chosen.insert(0, EARLY_RULE)
        if self.rules or self.early_rounds:
            opts["transform"] = [*fixed_transforms, *chosen] or None
        if self.packet_modes:
            levels, aligned, third = point[self.early_start - 3:self.early_start]
            opts.update(packet_levels=3 if levels else 2, packet_layout="aligned" if aligned else "packed",
                        packet_third_level_groups=third if levels else None)
        if self.route_sites:
            opts[ROUTE_SITE] = point[-1] or None
        return opts

    def constrain(self, model, counts, route_candidates=()):
        groups = self.groups
        for i in range(self.prefix_count, self.size):
            if self.is_binary(i):
                model.AddAllowedAssignments([counts[i]], [(0,), (groups,)])
        terminal = [count for rule, count in zip(self.rules, counts[self.prefix_count:]) if rule in TERMINALS]
        model.Add(sum(terminal) <= groups)
        if self.route_sites:
            # Positive ordinals are legal only for the exact pre-route SSA
            # configuration and policy that reported them.
            if route_candidates:
                alternate = model.NewBoolVar("alternate_route_site")
                model.Add(counts[-1] > 0).OnlyEnforceIf(alternate)
                model.Add(counts[-1] == 0).OnlyEnforceIf(alternate.Not())
                model.AddAllowedAssignments(counts, route_candidates).OnlyEnforceIf(alternate)
            else:
                model.Add(counts[-1] == 0)
        if self.packet_modes:
            levels, aligned, third = counts[self.early_start - 3:self.early_start]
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
    early_rounds = len(rows) if EARLY_RULE in rules and EARLY_GROUPS in EMISSION_DEFAULTS else 0
    scalar_rules = tuple(rule for rule in rules if not early_rounds or rule != EARLY_RULE)
    memory = MemoryChoices(groups, visits, scalar_rules, all(key in EMISSION_DEFAULTS for key in PACKET_MODES),
                           early_rounds, ROUTE_SITE in EMISSION_DEFAULTS and bool(set(rules) & set(ROUTE_RULES)))
    seed = memory.encode(options)
    fixed_transforms = [rule for rule in options.get("transform") or [] if rule not in rules]
    enabled = [i for i, axis in enumerate(("deep", "root", *["shallow"] * visits)) if axis in axes]
    enabled.extend(range(memory.prefix_count, memory.size))
    history = []

    def evaluate(point, trial, origin, prediction=None, status=None):
        score = measure(rows, trial, point[0])
        if early_rounds:
            requested = point[memory.early_start:memory.early_end]
            if any(requested) and "simulator_cycles" in score and "early_branch_bit_sites" not in score:
                raise RuntimeError("the compiler did not report its early branch-bit sites")
            actual = score.get("early_branch_bit_sites", [])
            if len(set(map(tuple, actual))) != len(actual) or any(
                not 0 <= r < early_rounds or not 0 <= g < requested[r] for r, g in actual
            ):
                raise RuntimeError("early branch-bit compiler hits are outside the requested prefixes")
            if trial.get(EARLY_GROUPS) is not None and "transform_sites" in score:
                count = dict(score["transform_sites"]).get(EARLY_RULE, 0)
                if count != len(actual):
                    raise RuntimeError("early branch-bit compiler site count does not match its reported sites")
            score.update(early_branch_bit_requested=sum(requested), early_branch_bit_applied=len(actual))
        if memory.route_sites and "simulator_cycles" in score and set(trial.get("transform") or []) & set(ROUTE_RULES):
            valid = score.get("route_lane_sites")
            selected = score.get("route_lane_selected")
            if valid is None or any(type(site) is not int or site < 0 for site in valid):
                raise RuntimeError("the compiler did not report valid route lane sites")
            if selected is not None and (selected != point[-1] or selected not in valid):
                raise RuntimeError("the compiler selected an unexpected route lane site")
            if point[-1] and selected is None:
                score["route_lane_refused"] = True
        history.append({"point": list(point), "origin": origin, "build_options": trial,
                        **score, "predicted_cycles": prediction, "solver_status": status})
        print(f"memory {point} ({origin}): {score.get('simulator_cycles', 'over scratch budget')}", flush=True)

    evaluate(seed, options, "seed")
    if "simulator_cycles" not in history[0]:
        raise ValueError("memory seed exceeds the scratch budget")
    if budget:
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            remaining = budget
            calibration_budget = min(budget if budget == 1 else budget - 1, len(memory.calibrations(seed)))
            for _ in range(calibration_budget):
                proposal = pool.apply(propose, (seed, groups, history, enabled, "calibration", memory))
                if proposal is None:
                    break
                point, prediction, status = proposal
                evaluate(point, options | memory.decode(point, fixed_transforms), "cp_sat_calibration", prediction, status)
                remaining -= 1
            for n in range(remaining):
                if early_rounds and n == 0:
                    strategy = "mixed"
                elif memory.route_sites and n % 4 == bool(early_rounds):
                    strategy = "route_site"
                else:
                    strategy = ("pairs", "rank", "pairs", "local")[n % 4]
                proposal = pool.apply(propose, (seed, groups, history, enabled, strategy, memory))
                if proposal is None and strategy != "rank":
                    strategy = "rank"
                    proposal = pool.apply(propose, (seed, groups, history, enabled, strategy, memory))
                if proposal is None:
                    break
                point, prediction, status = proposal
                if memory.route_sites and point[-1]:
                    base = next(row for row in history if tuple(row["point"][:-1]) == point[:-1]
                                and point[-1] in row.get("route_lane_sites", [])
                                and any(rule in ROUTE_RULES for rule in row["build_options"].get("transform") or []))
                    trial = base["build_options"] | {ROUTE_SITE: point[-1]}
                else:
                    trial = options | memory.decode(point, fixed_transforms)
                evaluate(point, trial, f"cp_sat_{strategy}", prediction, status)

    feasible = (row for row in history if "simulator_cycles" in row and
                (row["origin"] == "seed" or not row.get("route_lane_refused")))
    winner = min(feasible, key=lambda row: row["simulator_cycles"])
    return winner["build_options"], {
        "seed_cycles": history[0]["simulator_cycles"], "best_cycles": winner["simulator_cycles"],
        "best_point": winner["point"], "axes": list(axes), "available_rules": list(rules),
        "packet_modes": memory.packet_modes, "early_branch_bit_rounds": early_rounds,
        "route_lane_site_axis": memory.route_sites, "proposals": history,
    }
