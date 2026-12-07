"""Reproduce matched chooser and physical trials, with native and Python solvers in separate processes."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from projection import build, plan_for, read, shortlist


def save(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")


def prepare(root, original):
    fixture = read(Path(__file__).with_name("fixture.json"))
    ordinary = fixture["ordinary_options"]
    if original is None:
        original = root / "ordinary"
        build(ordinary, original, place=True)
    source = read(original / "ssa.json")
    if (
        sha256(json.dumps(source["ssa_ops"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        != fixture["ordinary_ssa_digest"]
        or sha256(json.dumps(read(original / "kernel.json")["instrs"], separators=(",", ":")).encode()).hexdigest()
        != fixture["ordinary_digest"]
    ):
        raise ValueError("ordinary input differs from the projection fixture")
    base = ordinary | {"transform": [t for t in ordinary["transform"] if t != "packet-address-mixed"]}
    save(root / "master.json", fixture["master"])
    payload = get_master(root)
    addresses = payload["addresses"]
    children = payload["children"]
    save(root / "base.json", base)
    save(
        root / "original.json",
        dict(
            directory=str(original), files={name: file_digest(original / name) for name in ("ssa.json", "kernel.json")}
        ),
    )
    catalogue = []
    for form in sorted({"a"} | {f for options in addresses.values() for f in options}):
        for dedicated in (False, True):
            forms = {site: form if form in ("a", *options) else "a" for site, options in addresses.items()}
            routes = sorted(children) if dedicated else []
            directory = root / f"template-{form}-{int(dedicated)}"
            import scheduler_rs

            try:
                build(plan_for(base, forms, routes), directory, place=True)
            except (scheduler_rs.ScratchBudgetExceeded, scheduler_rs.ScratchAllocationFailed, ValueError) as error:
                catalogue.append(dict(directory=directory.name, refusal=str(error)))
                continue
            catalogue.append(dict(directory=directory.name, forms=list(forms.items()), routes=routes))
    save(root / "catalogue.json", catalogue)


def get_master(root):
    payload = read(root / "master.json")
    for key in ("addresses", "children"):
        payload[key] = {tuple(site): choices for site, choices in payload[key]}
    return payload


def get_profiles(root, window):
    from store_window_choice import profile_sources

    fingerprints = {}

    def witnesses():
        for item in read(root / "catalogue.json"):
            if "refusal" not in item:
                forms = {tuple(site): form for site, form in item["forms"]}
                routes = [tuple(site) for site in item["routes"]]
                path = root / item["directory"] / "ssa.json"
                fingerprints[item["directory"]] = file_digest(path)
                yield forms, routes, read(path)

    profiles = profile_sources(witnesses(), window)
    return profiles | {"witnesses": fingerprints}


def signature(root, profiles):
    material = {
        "master": read(root / "master.json"),
        "base": read(root / "base.json"),
        "profiles": profiles,
        "original": read(root / "original.json")["files"],
    }
    return sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_digest(path):
    return sha256(path.read_bytes()).hexdigest()


def choose(root, window, budget):
    payload = get_master(root)
    profiles = get_profiles(root, window)
    for policy in ("soft-window", "fixed-window"):
        for label, prices in (("old", None), ("priced", profiles)):
            directory = root / f"{policy}-{label}"
            directory.mkdir(exist_ok=True)
            for name, pressure_only in (("choice", False), ("score", True)):
                binding = dict(
                    source=signature(root, profiles),
                    window=list(window),
                    budget=budget,
                    arm=directory.name,
                    objective=name,
                )
                try:
                    forms, routes, report = shortlist(
                        **payload, budget=budget, policy=policy, store_profiles=prices, pressure_only=pressure_only
                    )
                    result = dict(forms=list(forms.items()), routes=routes, summary=report)
                except ValueError as error:
                    result = dict(refusal=str(error))
                save(directory / f"{name}.json", result | {"binding": binding})


def outcomes(root):
    return sorted(root.glob("*-window-*/choice.json"))


def implementation(row):
    return {tuple(k): v for k, v in row["forms"]}, [tuple(k) for k in row["routes"]]


def place(root):
    import scheduler_rs

    base = read(root / "base.json")
    for choice in outcomes(root):
        chosen = read(choice)
        if "refusal" in chosen:
            report = {"refusal": chosen["refusal"]}
        else:
            forms, routes = implementation(chosen)
            try:
                report = build(plan_for(base, forms, routes), choice.parent, place=True)
                report["source_files"] = {
                    name: file_digest(choice.parent / name) for name in ("ssa.json", "kernel.json")
                }
            except (scheduler_rs.ScratchBudgetExceeded, scheduler_rs.ScratchAllocationFailed, ValueError) as error:
                report = {"refusal": str(error)}
        report["selection_files"] = {f: file_digest(choice.parent / f) for f in ("choice.json", "score.json")}
        save(choice.parent / "actual.json", report)


def physical(directory):
    from scripts.research.constant_issue_repair import instruction_digest
    from scripts.research.retime_scratch import retime
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "physical-scratch-retime"))
    from evidence import prove_memory

    source = read(directory / "kernel.json")
    after, _ = retime(source)
    return dict(
        physical=len(after["instrs"]),
        native=len(source["instrs"]),
        native_sha256=instruction_digest(source["instrs"]),
        physical_sha256=instruction_digest(after["instrs"]),
        ssa_sha256=sha256((directory / "ssa.json").read_bytes()).hexdigest(),
        symbolic=prove_memory(read(directory / "ssa.json"), source, after),
    )


def audit(root, window):
    from store_window_choice import check_placed, source_context

    profiles = get_profiles(root, window)
    baseline = read(root / "original.json")
    original = Path(baseline["directory"])
    if any(file_digest(original / name) != expected for name, expected in baseline["files"].items()):
        raise ValueError("ordinary fallback changed after discovery")
    expected = {f"{policy}-{label}" for policy in ("soft-window", "fixed-window") for label in ("old", "priced")}
    if {path.parent.name for path in outcomes(root)} != expected:
        raise ValueError("missing or unexpected matched arm")
    stamp = signature(root, profiles)
    budgets = set()
    results = {}
    for choice in outcomes(root):
        name = choice.parent.name
        report = read(choice.parent / "actual.json")
        for fname in ("choice", "score"):
            path = choice.parent / (fname + ".json")
            binding = read(path)["binding"]
            if (binding["source"], binding["window"], binding["arm"], binding["objective"]) != (
                stamp,
                list(window),
                name,
                fname,
            ):
                raise ValueError("ranked source, window, policy or objective differs")
            budgets.add(binding["budget"])
            if len(budgets) != 1:
                raise ValueError("different deterministic budgets in matched trial")
            if file_digest(path) != report["selection_files"][path.name]:
                raise ValueError("placed ranking does not match")
        if "refusal" in report:
            results[name] = report
            continue
        forms, routes = implementation(read(choice))
        for fname, expected in report["source_files"].items():
            if file_digest(choice.parent / fname) != expected:
                raise ValueError("placed artifact differs")
        context = source_context(read(choice.parent / "ssa.json"), forms, routes)
        if profiles["context"] is not None and context != profiles["context"]:
            raise ValueError("placed configuration differs from priced source context")
        if name.endswith("-priced"):
            try:
                check_placed(read(choice.parent / "ssa.json"), forms, routes, profiles)
            except ValueError as error:
                results[name] = {"refusal": str(error)}
                continue
        results[name] = physical(choice.parent) | {
            "choice": read(choice)["summary"],
            "score": (score := read(choice.parent / "score.json")).get("summary", score.get("refusal")),
            "requested_deterministic_time": read(choice)["binding"]["budget"],
            "work": report["work"],
            "peak_scratch": report["scratch"],
        }
    results = {"ordinary": physical(original)} | results
    winners = {}
    for label in ("old", "priced"):
        eligible = [
            name
            for name, row in results.items()
            if "physical" in row and (name == "ordinary" or name.endswith("-" + label))
        ]
        winners[label] = min(eligible, key=lambda name: results[name]["physical"])
    save(root / "service-trial.json", dict(window=window, source=stamp, results=results, winners=winners))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["prepare", "choose", "place", "audit"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--original", type=Path)
    parser.add_argument("--window", nargs=2, type=int, default=(60, 104), metavar=("RELEASE", "TRAILING"))
    parser.add_argument("--budget", type=float, default=1.0)
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.stage == "prepare":
        root.mkdir(exist_ok=False)
        prepare(root, args.original.resolve() if args.original else None)
    elif args.stage == "choose":
        choose(root, args.window, args.budget)
    elif args.stage == "place":
        place(root)
    else:
        audit(root, args.window)


if __name__ == "__main__":
    main()
