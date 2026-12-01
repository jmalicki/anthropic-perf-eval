import json, sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent / "ppd_models"))
import l2_stage1, l4_stage2
# Two sites in one cohort. Setup S (release 10) is read only by site s1's alt "a".
# Site s2's alt "a" does not read S. Exact optimum: s2=a, s1=b -> makespan small.
inst = {"name": "adv_setup_cohort", "resources": {"alu":12,"valu":6,"load":2,"store":2,"flow":1},
  "scratch_words": 1536, "horizon": 30, "inputs": {"in": {"ready": 0, "words": 8}},
  "setup": {"S": {"engine": "valu", "words": 8, "release": 10, "external_readers": False}},
  "sites": [
   {"id": "s1", "cohort_key": "C", "alts": {
      "a": {"ops": [{"id": "o", "engine": "valu", "preds": ["in", "S"]}], "out": "o"},
      "b": {"ops": [{"id": "o", "engine": "valu", "preds": ["in"]}], "out": "o"}},
    "readers": [{"id": "r", "engine": "store"}]},
   {"id": "s2", "cohort_key": "C", "alts": {
      "a": {"ops": [{"id": "o", "engine": "valu", "preds": ["in"]}], "out": "o"},
      "b": {"ops": [{"id": "o", "engine": "valu", "preds": ["in"]}, {"id":"o2","engine":"valu","preds":["o"]}], "out": "o2"}},
    "readers": [{"id": "r", "engine": "store"}]}]}
ex = l4_stage2.solve(inst, {}, time_limit=10)
print("exact", ex["status"], ex["value"], ex.get("encoding"))
an = l2_stage1.analyse(inst)
for g in ("site", "cohort"):
    r = l2_stage1.stage1_lb(inst, an, {}, granularity=g)
    print(g, "root lb", r["status"], r["lb"])
    ob = l2_stage1.obbt_counts(inst, ex["value"], granularity=g)
    print(g, {k: v["interval"] for k, v in ob["intervals"].items()})
