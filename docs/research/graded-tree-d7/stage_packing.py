"""Cover sparse, already produced stage triples with disjoint VSTORE windows."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class StageWindow:
    offset: int
    tick: int
    words: tuple[int | None, ...]


def pack_stage_windows(
    starts: Iterable[int],
    live: Mapping[int, tuple[int, int]],
    *,
    record_width: int = 3,
    window_width: int = 8,
) -> tuple[StageWindow, ...]:
    """Pack complete records and retain the reaching word versions for each slot.

    The caller supplies every live field near the windows and verifies that each
    store lies in a disposable region. The returned tick is the latest original
    capture clock of the packed fields. Overlap with independently staged fields
    requires a separate store-order proof.
    """
    if not 0 < record_width <= window_width:
        raise ValueError("record must fit in the store window")
    tiles: list[tuple[int, list[int]]] = []
    for start in sorted(starts):
        if not tiles or start + record_width > tiles[-1][0] + window_width:
            if tiles and start < tiles[-1][0] + window_width:
                raise ValueError("store windows overlap")
            tiles.append((start, []))
        tiles[-1][1].append(start)
    result = []
    for start, rows in tiles:
        demanded = {row + lane for row in rows for lane in range(record_width)}
        if len(demanded) != record_width * len(rows):
            raise ValueError("live record fields overlap")
        footprint = range(start, start + window_width)
        if {word for word in footprint if word in live} != demanded:
            raise ValueError("window would overwrite an independently staged field")
        tick = max(live[word][0] for word in demanded)
        words = tuple(live[word][1] if word in demanded else None for word in footprint)
        result.append(StageWindow(start, tick, words))
    return tuple(result)
