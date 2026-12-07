"""Pin each physical implementation in the identical exported native XOR model."""

import argparse
import json
from pathlib import Path
import runpy

compare = runpy.run_path(str(Path(__file__).resolve().parents[1] / "joint-packet-payload" / "controls.py"))["compare"]
arms = ("packed", "direct", "packed_fma")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+", type=Path)
    parser.add_argument("--replay-directory", type=Path)
    args = parser.parse_args()
    result = []
    for i, path in enumerate(args.models):
        target = args.replay_directory / str(i) if args.replay_directory else None
        result.append(compare(path, 2.0, arms=arms, verify=arms, replay_directory=target))
    print(json.dumps(result, indent=2))
