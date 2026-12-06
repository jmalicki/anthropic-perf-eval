"""Replay the guarded dual16 terminal rotation or compare its reduced DAGs."""

import argparse
import gzip
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

from balance import rotate, rotations

GUARD_REVISION = "975b8a454f018900b642fe54ea38bb4e7a869203"
GUARD_STUDY_SHA256 = "b12a3bc913860fdcff7b2fb30d29f687dd94a9153048370b9a77f3f77d8b5ce3"
GUARD_RECEIPT_SHA256 = "baa2852cda53cc64f052a7f92f8b663150a68f1bbd62887e80c26fab1dc4a2c5"
GUARD_TAPE_SHA256 = "7c095fd455f527efea89847513d6711e22a1b4e4e60a4ce99b6d68d4c8551772"


def pinned_bytes(path, expected):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"input differs from pinned #710 revision: {path}")
    return raw


def verify_ordinal(guard, body, control, computed=None):
    if (
        guard.guarded.digest(body) != control["body_sha256"]
        or guard.guarded.issues(body) != control["issues"]
        or len(body) != control["cycles"]
    ):
        raise ValueError("ordinal control does not match the pinned #710 receipt")
    if computed is not None and computed != {key: value for key, value in control.items() if key != "replay"}:
        raise ValueError("recomputed ordinal metadata differs from the pinned #710 receipt")


def verify_guarded(guard, path, receipt):
    body = json.loads(gzip.decompress(pinned_bytes(path, GUARD_TAPE_SHA256)))
    if guard.guarded.digest(body) != receipt["guarded_sha256"] or len(body) != receipt["guarded_static_bundles"]:
        raise ValueError("guarded control does not match the pinned #710 receipt")
    for header, arm in receipt["arms"].items():
        control = arm["guarded"]
        observed = guard.guarded.replay(body, int(header), control["issues"])
        if observed != control["replay"]:
            raise ValueError(f"guarded control replay differs on ABI{header}")
    return {
        "source_revision": GUARD_REVISION,
        "receipt_sha256": GUARD_RECEIPT_SHA256,
        "body_sha256": receipt["guarded_sha256"],
        "arms": {header: arm["guarded"] for header, arm in receipt["arms"].items()},
    }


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
    args = p.parse_args()
    guard_source = pinned_bytes(args.guard_study, GUARD_STUDY_SHA256)
    spec = importlib.util.spec_from_file_location("guard_study", args.guard_study)
    if spec is None or spec.loader is None:
        raise ValueError("could not import the guarded source study")
    guard = importlib.util.module_from_spec(spec)
    exec(compile(guard_source, str(args.guard_study), "exec"), guard.__dict__)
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

    trusted = json.loads(pinned_bytes(args.guard_study.with_name("receipt.json"), GUARD_RECEIPT_SHA256))
    if trusted["source_sha256"] != guard.EXPECTED:
        raise ValueError("pinned #710 receipt has a different source")
    ordinal_control = trusted["matched_control"]
    cached_control = None
    if args.control_tape is not None:
        cached_control = json.loads(args.control_tape.read_bytes())["instrs"]
        verify_ordinal(guard, cached_control, ordinal_control)
    guarded_control = verify_guarded(guard, args.guard_study.with_name("guarded-894.json.gz"), trusted)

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
        if header is None and cached_control is not None:
            body, result = cached_control, {key: value for key, value in ordinal_control.items() if key != "replay"}
        elif header is None:
            body, result = baseline_pooled(code, Capture(), header)
            verify_ordinal(guard, body, ordinal_control, computed=result)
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
    path = args.out / "receipt.json"
    report = json.loads(path.read_bytes())
    if report["matched_control"].get("replay") != ordinal_control["replay"]:
        raise ValueError("ordinal control replay differs from the pinned #710 receipt")
    report["guarded_control"] = guarded_control
    replacement = path.with_suffix(".checked.json")
    with replacement.open("x") as destination:
        json.dump(report, destination, indent=2)
        destination.write("\n")
    replacement.replace(path)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("The guarded replay requires assertions enabled")
    main()
