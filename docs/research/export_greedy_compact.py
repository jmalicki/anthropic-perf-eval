"""Stream the existing graded compiler plan's SSA JSON into gzip."""

import argparse
import gzip
import json
import multiprocessing
import os
import shutil
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=16)
    args = parser.parse_args()
    repo = args.repo.resolve()
    args.out = args.out.resolve()
    os.chdir(repo)
    sys.path.insert(0, str(repo))
    from kernel_build_args import build_kernel_with_args
    from solver.emission_plan import expand_plan

    plan = json.loads((repo / "docs/studies/stage1-graded-884-plan.json").read_text())
    fifo = args.out.with_suffix(".fifo")
    os.mkfifo(fifo)
    try:
        output_fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except BaseException:
        fifo.unlink()
        raise

    def consume():
        with os.fdopen(output_fd, "wb") as stream:
            with gzip.GzipFile(fileobj=stream, mode="wb") as destination, fifo.open("rb") as source:
                shutil.copyfileobj(source, destination)

    worker = multiprocessing.get_context("fork").Process(target=consume, daemon=True)
    worker.start()
    os.close(output_fd)
    try:
        plan["rounds"] = args.rounds
        plan["access"] = plan["access"][: args.rounds]
        emission = expand_plan(plan, args.rounds, 32, 10)
        options = dict(plan["build_options"], rounds=args.rounds)
        for key in ("two_bit_path_prefix", "deep_pointer_prefix", "packet_address_reuse_prefix"):
            if options.get(key) is not None:
                options[key] = options[key][: args.rounds]
        for key in ("packet_strided_selects", "packet_address_full_bias_sites"):
            if options.get(key) is not None:
                options[key] = [site for site in options[key] if site[0] < args.rounds]
        _, stats = build_kernel_with_args(emission_plan=emission, output_json=str(fifo), verbose=False, **options)
        worker.join()
        if worker.exitcode != 0:
            raise RuntimeError(f"gzip worker failed: {worker.exitcode}")
        print({"cycles": stats.get("cycles"), "peak_live": stats.get("peak_live")})
    finally:
        if worker.is_alive():
            worker.terminate()
            worker.join()
        fifo.unlink()


if __name__ == "__main__":
    main()
