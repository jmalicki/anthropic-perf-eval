"""Replay the guarded dual16 terminal rotation or compare its reduced DAGs."""

import argparse
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

from balance import rotate, rotations


class Capture:
    """Keep existing ordinal output in memory while checking large tapes."""

    def __init__(self, files=None, name=None):
        self.files = {} if files is None else files
        self.name = name

    def mkdir(self):
        pass

    def __truediv__(self, key):
        return Capture(self.files, key)

    def write_text(self, value):
        self.files[self.name] = value.encode()

    def read_bytes(self):
        return self.files[self.name]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("guard_study", type=Path, help="The guarded dual16 rewrite.py from #710")
    p.add_argument("source", type=Path)
    p.add_argument(
        "--out",
        type=Path,
        help="Fresh output path. Omit for the reduced CP comparison.",
    )
    p.add_argument("--control-tape", type=Path, help="Optional exact #710 ordinal control kernel.json")
    p.add_argument("--control-receipt", type=Path, help="Receipt verifying the optional control tape")
    args = p.parse_args()
    if (args.control_tape is None) != (args.control_receipt is None):
        p.error("the cached control requires both tape and receipt")
    spec = importlib.util.spec_from_file_location("guard_study", args.guard_study)
    if spec is None or spec.loader is None:
        raise ValueError("could not import the guarded source study")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    code = guard.guarded.read_gzip(args.source)
    if guard.guarded.digest(code) != guard.EXPECTED:
        raise ValueError("unexpected matched dual16 source")
    original_versions, _ = guard._versions(code, guard.problem.SCRATCH_SIZE)
    if rotations(code, original_versions):
        raise ValueError("the original lazy-parity readers must prevent rotation")
    if args.out is None:
        from mechanism import run

        (program, sites, _), _ = guard.rewrite(code, 7)
        print(json.dumps(run(program, sites, rotations(program, sites)), sort_keys=True, indent=2))
        return

    from colors import allocate
    from dispatch import compose
    from scripts.research import stored_d9_reallocate as pooled_allocator

    baseline_rewrite = guard.rewrite
    baseline_pooled = guard.pooled

    def rewrite(program, header):
        product, notes = baseline_rewrite(program, header)
        code, sites, _ = product
        edits = rotate(sites, rotations(code, sites))
        if edits["lanes"] != 256:
            raise ValueError("unexpected number of source-matched XOR rotations")
        return product, notes | {"rotations": edits}

    stock_allocate = pooled_allocator.allocate

    def reserve_guard_word(layout, size, **options):
        return stock_allocate(layout, size - 1, **options)

    def pooled(code, out, header=None):
        if header is None and args.control_tape is not None:
            archived = json.loads(args.control_receipt.read_bytes())
            body = json.loads(args.control_tape.read_bytes())["instrs"]
            result = archived["matched_control"]
            if (
                archived["source_sha256"] != guard.EXPECTED
                or result["body_sha256"] != guard.guarded.digest(body)
                or result["issues"] != guard.guarded.issues(body)
                or result["cycles"] != len(body)
            ):
                raise ValueError("archived ordinal control does not match its source receipt")
        elif header is None:
            body, result = baseline_pooled(code, Capture(), header)
        else:
            with patch.object(pooled_allocator, "allocate", reserve_guard_word):
                body, result = baseline_pooled(code, Capture(), header)
        return body, result | {"preordinal_cycles": len(code)}

    from types import SimpleNamespace

    original_guard = SimpleNamespace(
        compose=guard.compose, problem=guard.problem, prove=guard.prove, slot_effects=guard.slot_effects
    )
    with (
        patch.object(guard, "rewrite", rewrite),
        patch.object(guard, "compose", lambda arms: compose(original_guard, arms)),
        patch.object(guard, "pooled", pooled),
        patch.object(guard.guarded.scratch_repack, "_place", allocate),
        patch.object(sys, "argv", [str(args.guard_study), str(args.source), str(args.out)]),
    ):
        guard.main()


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("The guarded replay requires assertions enabled")
    main()
