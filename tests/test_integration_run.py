"""integration_run: arm planning stays within one slot budget (no builds)."""
from scripts.research import integration_run as ir


def test_arm_count_and_forward_step(monkeypatch, tmp_path):
    built = []

    def fake_arm(name, plan, options, rounds, out, encoding, points):
        built.append(name)
        n = len([t for t in options["transform"] if t in ir.APPEND_ORDER]) + bool(options.get("packet_strided_selects"))
        return {lab: {"proved": True, "passed": True, "cycles": 895 - n, "lanes": 53000, "instrs": []}
                for lab, _ in points}

    monkeypatch.setattr(ir, "run_arm", fake_arm)
    monkeypatch.setattr(ir, "finish_best", lambda arm, rows, out, ctl: {
        "arm": arm, "min": min(r["cycles"] for r in rows.values())})
    features = dict(ir.FEATURES)
    for k in ("R15-8", "R15-16", "R4-8"):
        features[k] = dict(features[k], extend={"packet_strided_selects": [[15, 0, 0]]})
    plan = {"build_options": {"transform": ["pure-cse"], "values_only": True}}
    results = ir.run_16(plan, ir.usable(features), tmp_path, "", lambda e: None)
    arms = {r["arm"] for r in results}
    assert "control" in arms
    assert len(built) == len(arms) <= 40  # 8 builds each: <= 320 builds
    options = ir.options_for(plan["build_options"], ["HR", "VC", "FOLD", "PI"], features)
    assert options["transform"] == ["pure-cse", "vector-constants", "hash-tail-fold", "header-read",
                                    "pointer-increments"]
