"""Replay all four lowered stock tapes and compare their retiming results."""

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from problem import DebugInfo, Machine, reference_kernel2


def capture(path):
    calibration = None
    samples = None
    arms = {}
    counts = {}
    for line in path.read_text().splitlines():
        if line.startswith("Initial optimization model "):
            counts["model_fingerprint"] = re.search(r"model_fingerprint: (0x[0-9a-f]+)", line)[1]
        elif line.startswith("branches: "):
            counts["branches"] = int(line.split()[1])
        elif line.startswith("STOCK_CAL "):
            if calibration is not None:
                raise ValueError("duplicate calibration")
            calibration = json.loads(line.removeprefix("STOCK_CAL "))
        elif line.startswith("STOCK_REPLAY "):
            data = json.loads(line.removeprefix("STOCK_REPLAY "))
            key = (data["budget"], data["open"])
            if key in arms or (samples is not None and samples != data["samples"]):
                raise ValueError("inconsistent shared stock samples or repeated tape")
            samples = data["samples"]
            arms[key] = {"tape": data["tape"], "scratch": data["scratch"]}
        elif line.startswith("STOCK_RESULT "):
            data = json.loads(line.removeprefix("STOCK_RESULT "))
            key = (data["budget"], data["open"])
            arm = arms.setdefault(key, {})
            if "result" in arm:
                raise ValueError("duplicate stock result")
            data["branches"] = counts.pop("branches")
            data["model_fingerprint"] = counts.pop("model_fingerprint")
            arm["result"] = data
    if calibration is None or samples is None:
        raise ValueError("incomplete experiment")
    return {"calibration": calibration, "samples": samples, "arms": [arms[k] for k in sorted(arms)]}


def check(evidence):
    c = evidence["calibration"]
    budgets = [c["greedy_peak"] - 1, c["ordinary"]]
    observed = [(a["result"]["budget"], a["result"]["open"]) for a in evidence["arms"]]
    if observed != [(w, flag) for w in budgets for flag in (False, True)]:
        raise ValueError("not a matched pair at each capacity")
    samples = evidence["samples"]
    if [m[4] for m, _ in samples] != [7, 8]:
        raise ValueError("different stock input layouts")
    for memory, expected in samples:
        reference = memory.copy()
        for _ in reference_kernel2(reference):
            pass
        start, size = memory[6], memory[2]
        if expected[start : start + size] != reference[start : start + size]:
            raise ValueError("SSA output values disagree with independent scalar reference")
    summaries = []
    for arm in evidence["arms"]:
        if "tape" not in arm:
            raise ValueError(f"no physical tape for stock result {arm['result']}")
        r, tape = arm["result"], arm["tape"]
        if r["allocation_exceeded"] or arm["scratch"] != r["budget"] + 1:
            raise ValueError("invalid physical allocation")
        for memory, expected in samples:
            machine = Machine(memory, tape, DebugInfo({}), n_cores=1, scratch_size=arm["scratch"])
            machine.enable_pause = False
            machine.run()
            if machine.cycle != r["makespan"] or machine.mem != expected:
                raise ValueError("physical tape disagrees with the complete SSA memory or cycle count")
        count = sum(len(slots) for bundle in tape for slots in bundle.values())
        summaries.append(dict(r, physical_issues=count, full_memory_replays=len(samples)))
    return {"calibration": c, "arms": summaries}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-log", type=Path, help="check a fresh ignored Cargo test transcript")
    args = parser.parse_args()
    if args.native_log:
        evidence = capture(args.native_log)
    else:
        raw = gzip.decompress((HERE / "evidence.json.gz").read_bytes())
        if sha256(raw).hexdigest() != "06540926d721f3a74e65f27edbf53b20da0cb0c69deb3e15c305793f9f8cf35a":
            raise ValueError("changed stock evidence")
        evidence = json.loads(raw)
    print(json.dumps(check(evidence), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
