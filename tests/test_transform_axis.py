"""transform_axis: subset search, zero-site pruning and requirements, without builds."""
from scripts.research import transform_axis as ta

# Measured on the 895 plan, one neighbourhood run per arm (endpoint-fill.md section 10).
MINS = {(): 895, ("header-read",): 895, ("pointer-increments",): 896,
        ("header-read", "pointer-increments"): 894}


def fake_arm(name, plan, options, rounds, out, encoding, points):
    extra = tuple(t for t in options["transform"] if t in ta.RULES)
    sites = {t: (0 if t == "hash-tail-fold" else 3) for t in extra}
    return {lab: {"proved": True, "passed": True, "cycles": MINS.get(extra, 897), "lanes": 53270,
                  "transform_sites": sites} for lab, _ in points}


def test_pair_effect_found_and_zero_site_rule_pruned(monkeypatch, tmp_path):
    monkeypatch.setattr(ta, "run_arm", fake_arm)
    plan = {"build_options": {"transform": ["pure-cse"], "values_only": True}}
    result = ta.search(plan, ["header-read", "pointer-increments", "hash-tail-fold"], 16, tmp_path, None)
    assert result["best"]["rules"] == ["header-read", "pointer-increments"]
    assert result["dropped_zero_sites"] == ["hash-tail-fold"]
    # Subsets containing the dead rule beyond its first trial are not built.
    assert "header-read+pointer-increments+hash-tail-fold" not in result["trials"]


def test_requirements_remove_an_axis():
    assert ta.eligible({"values_only": False}, ["header-read", "pointer-increments", "hash-tail-fold"]) == \
        ["header-read", "pointer-increments"]


def test_failed_builds_are_not_zero_sites(monkeypatch, tmp_path):
    def broken(name, plan, options, rounds, out, encoding, points):
        bad = [t for t in options["transform"] if t in ta.RULES]
        return {lab: ({"error": "build: unknown transform"} if bad else
                      {"proved": True, "passed": True, "cycles": 895, "lanes": 1, "transform_sites": {}})
                for lab, _ in points}
    monkeypatch.setattr(ta, "run_arm", broken)
    result = ta.search({"build_options": {"transform": []}}, ["header-read"], 16, tmp_path, None)
    assert result["dropped_zero_sites"] == []
    assert result["failed_trials"] == ["header-read"]


def test_failed_pair_prunes_only_its_supersets_and_exclusive_sites(monkeypatch, tmp_path):
    seen = []

    def arm(name, plan, options, rounds, out, encoding, points):
        t = tuple(x for x in options["transform"] if x in ta.RULES)
        sites = options.get("packet_strided_selects") or []
        seen.append((t, len(sites)))
        if set(t) == {"header-read", "pointer-increments"}:
            return {lab: {"error": "build: failed"} for lab, _ in points}
        return {lab: {"proved": True, "passed": True, "cycles": 895, "lanes": 1,
                      "transform_sites": {r: 1 for r in t}} for lab, _ in points}

    monkeypatch.setattr(ta, "run_arm", arm)
    plan = {"build_options": {"transform": []}}
    r = ta.search(plan, ["header-read", "pointer-increments", "r15-8", "w16"], 16, tmp_path, None)
    assert r["failed_trials"] == ["header-read+pointer-increments"]
    # Each rule of the failed pair is still tried with the others.
    assert "header-read+r15-8" in r["trials"] and "pointer-increments+w16" in r["trials"]
    assert not any("r15-8" in t and "w16" in t for t in r["trials"])  # exclusive site sets
    assert "header-read+pointer-increments+r15-8" not in r["trials"]   # superset of a failure
    opts = ta.options_for({"transform": ["x"]}, ["r15-8", "r4-8"])
    assert opts["packet_layout"] == "child-first" and len(opts["packet_strided_selects"]) == 16
    assert ta.options_for({"transform": ["x"]}, ["hash-tail-fold", "vector-constants"])["transform"] == \
        ["x", "vector-constants", "hash-tail-fold"]
