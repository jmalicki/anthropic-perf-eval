#!/usr/bin/env python3
"""Verify exact issue implications in the archived W6 calendar without a solve."""

from collections import defaultdict, deque
import json
from pathlib import Path
import sys

from prefix_core import inputs, issue_record, study

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "packages/cpsat_lab"))
from cpsat_lab import build_boolean_lp

# Each entry gives the original clock and date of a conclusion and its premises.
# The archived issues identify the resource and signed mode for these clock dates.
IMPLICATIONS = (
    (("c1", 0), (("c7132", 2),)),
    (("c28", 0), (("c7132", 2), ("c29", 0))),
    (("c7131", 1), (("c7132", 2),)),
    (("c24", 1), (("c35", 2),)),
    (("c875", 2), (("alu_c876_1", 3),)),
    (("c37", 2), (("c39", 3),)),
    (("c38", 2), (("c40", 3),)),
    (("c41", 2), (("c45", 3),)),
    (("c42", 2), (("c46", 3),)),
    (("c44", 2), (("c48", 3),)),
    (("c49", 2), (("c35", 2), ("alu_c876_1", 3), ("c18", 1))),
)


def closure(lp, affected, pins):
    values = [lo if lo == hi else None for lo, hi in lp.bounds]
    for i in pins:
        study.require(values[i] != 0, "cannot propagate an inconsistent premise")
        values[i] = 1
    pending = deque(range(len(lp.rows)))
    queued = set(pending)
    while pending:
        row_index = pending.popleft()
        queued.remove(row_index)
        row = lp.rows[row_index]
        unfixed = []
        minimum = 0
        for i, coefficient in row.coefficients:
            value = values[i]
            if value is None:
                preferred = int(coefficient < 0)
                unfixed.append((i, preferred, abs(coefficient)))
                value = preferred
            minimum += coefficient * value
        slack = row.upper - minimum
        study.require(slack >= 0, "premises already violate a projected row")
        for i, preferred, penalty in unfixed:
            if penalty > slack:
                values[i] = preferred
                changed = [j for j in affected[i] if j not in queued and j != row_index]
                pending.extend(changed)
                queued.update(changed)
    return values


def main():
    original, source, _, archived, digest = inputs()
    records = {index: issue_record(source, key) for key, index in archived}
    by_date = {(record["clock"], record["tick"]): index for index, record in records.items()}
    study.require(len(by_date) == len(records), "ambiguous archived clock and date")
    # Normalization preserves every projected Boolean assignment. The constant
    # objective supplies metadata required by the shared Boolean LP builder.
    original.minimize(0)
    lp = build_boolean_lp(original)
    affected = defaultdict(list)
    for row_index, row in enumerate(lp.rows):
        for i, _ in row.coefficients:
            affected[i].append(row_index)

    omitted = {by_date[conclusion] for conclusion, _ in IMPLICATIONS}
    for conclusion, premises in IMPLICATIONS:
        pins = [by_date[date] for date in premises]
        study.require(omitted.isdisjoint(pins), "dependency would reuse an omitted issue")
        values = closure(lp, affected, pins)
        study.require(values[by_date[conclusion]] == 1, f"unproved issue implication {conclusion}")
    print(
        json.dumps(
            {
                "source_sha256": study.SHA,
                "archive_sha256": digest,
                "verified_implications": len(omitted),
                "remaining_premises": [record for index, record in records.items() if index not in omitted],
            }
        )
    )


if __name__ == "__main__":
    main()
