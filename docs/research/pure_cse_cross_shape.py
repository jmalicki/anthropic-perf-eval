"""Build and compare the real compiler's pure-CSE off/on programs."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    root = parser.parse_args().repo.resolve()
    with tempfile.TemporaryDirectory(prefix="pure-cse-shapes-") as tmp:
        out = Path(tmp)
        for batch, rounds in ((32, 3), (16, 5)):
            files = []
            for enabled in (False, True):
                path = out / f"b{batch}-r{rounds}-{'on' if enabled else 'off'}.json"
                cmd = [sys.executable, "generate_ssa_kernel.py", "--forest-height", "10",
                       "--batch-size", str(batch), "--rounds", str(rounds), "--values-only",
                       "--memory-contract", "graded", "--use-greedy", "--no-validate",
                       "--quiet", "--output-json", str(path)]
                if enabled:
                    cmd += ["--transform", "pure-cse"]
                subprocess.run(cmd, cwd=root, check=True)
                raw = path.read_bytes()
                data = json.loads(raw)
                print(json.dumps({"shape": [batch, rounds], "cse": enabled,
                                  "sha256": hashlib.sha256(raw).hexdigest(),
                                  "ssa_ops": len(data["ssa_ops"]), "scheduled_ops": data["total_ops"],
                                  "schedule_cycles_including_pauses": data["total_cycles"],
                                  "peak_live_words": data["peak_live_words"],
                                  "pure_cse": data.get("pure_cse")}), flush=True)
                files.append(str(path))
            subprocess.run([sys.executable, "-m", "verification.ssa_equivalence", *files,
                            "--temporal-memory", "--values-only"], cwd=root, check=True)


if __name__ == "__main__":
    main()
