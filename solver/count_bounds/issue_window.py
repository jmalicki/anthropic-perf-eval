"""An absolute bundle window with fixed issue demand from outside the solve."""

from dataclasses import dataclass


@dataclass(frozen=True)
class IssueWindow:
    start: int
    outside: tuple[dict[str, int], ...]

    def __post_init__(self):
        if self.start < 0 or not self.outside:
            raise ValueError("an issue window needs nonnegative, nonempty bundle bounds")

    @property
    def stop(self):
        return self.start + len(self.outside)

    def add_capacity(self, model, intervals, caps):
        if intervals.keys() - caps.keys() or any(bundle.keys() - caps.keys() for bundle in self.outside):
            raise ValueError("issue calendar contains an engine without a capacity")
        for engine, cap in caps.items():
            slots = list(intervals.get(engine, ()))
            demands = [1] * len(slots)
            for pc, bundle in enumerate(self.outside, self.start):
                occupied = bundle.get(engine, 0)
                if not 0 <= occupied <= cap:
                    raise ValueError(f"invalid outside occupancy at {pc} on {engine}: {occupied}")
                if occupied and slots:
                    slots.append(model.new_fixed_size_interval_var(pc, 1, f"outside:{engine}:{pc}"))
                    demands.append(occupied)
            if slots:
                model.add_cumulative(slots, demands, cap)
