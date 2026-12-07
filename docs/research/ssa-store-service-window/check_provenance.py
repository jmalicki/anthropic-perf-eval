"""Check that re-analysis cannot attach an archived score to a different price or budget."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from trial import audit, file_digest, read, save


def expect_rejection(root, window, message):
    try:
        audit(root, window)
    except ValueError as error:
        if message not in str(error):
            raise
    else:
        raise AssertionError("archive mismatch accepted")


def check(original):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in ("catalogue.json", "master.json", "base.json", "original.json"):
            (root / name).symlink_to(original / name)
        for entry in read(original / "catalogue.json"):
            (root / entry["directory"]).symlink_to(original / entry["directory"])
        name = "fixed-window-old"
        inspected = root / name
        inspected.mkdir()
        for filename in ("score.json", "choice.json", "actual.json"):
            (inspected / filename).write_bytes((original / name / filename).read_bytes())
        expect_rejection(root, (0, 0), "missing or unexpected matched arm")
        for arm in ("soft-window-old", "soft-window-priced", "fixed-window-priced"):
            (root / arm).symlink_to(original / arm)
        expect_rejection(root, (0, 0), "ranked source, window")
        score = read(inspected / "score.json")
        window = score["binding"]["window"]
        score["binding"]["budget"] *= 2
        save(inspected / "score.json", score)
        report = json.loads((inspected / "actual.json").read_bytes())
        # Reattest both input bytes. Reject the comparison on its
        # unequal deterministic budgets independently of the artifact hash.
        report["selection_files"]["score.json"] = file_digest(inspected / "score.json")
        save(inspected / "actual.json", report)
        expect_rejection(root, window, "different deterministic budgets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    check(parser.parse_args().directory.resolve())
