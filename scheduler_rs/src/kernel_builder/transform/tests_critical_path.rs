//! Tests of the critical-path rules (`reassociate-gather-xor`, `index-early-*`,
//! `select-xor-pushdown-*`): each reproduces the emission of its flag
//! (`--reassociate-gather-xor`, `--index-early-terms`, `--select-xor-pushdown`), alone and
//! together in any order, on the default emission and on the best-kernel configurations; site
//! counts follow from the plan; rewritten programs keep their outputs; perturbed input is
//! rejected with named reasons.

use super::critical_path::{
    apply_gather_xor, apply_index_early, apply_select_xor, GatherXorRule, IndexEarlyRule, IndexEarlySites,
    SelectXorRounds, SelectXorRule,
};
use super::graph::SsaGraph;
use super::rule::Rule;
use super::tests::{canonical_ops, clone_program, first_difference, flow90_plan, raw_program};
use super::tests_index::{dce, stale_alternatives, with_flags};
use super::tests_interp::outputs;
use crate::kernel_builder::config::{
    AccessEncoding, CachedSelect, IndexEarlyTerms, IndexForm, ProblemSpec, SelectBitSource, SelectXorPushdown,
    TransformKind,
};
use crate::kernel_builder::pipeline::passes::transform::apply_transform_with;
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};
use TransformKind::{
    IndexEarlyFinal, IndexEarlyFirstGather, ReassociateGatherXor, SelectXorPushdownAll, SelectXorPushdownFirstPass,
};

// ----------------------------------------------------------------------------
// Configurations and expected site counts
// ----------------------------------------------------------------------------

/// The path-bit plan of the best kernel (`docs/emission_plans/path_flow90.json`): its one
/// mixed round is 12 groups gathering, then 20 `bits`.
fn path_flow90_plan(spec: &ProblemSpec) -> Vec<Vec<AccessEncoding>> {
    let named = |s: &str| AccessEncoding::from_str(s).unwrap();
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../docs/emission_plans/path_flow90.json");
    let file: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let access = file["access"].as_array().unwrap();
    assert_eq!(access.len(), spec.rounds);
    access
        .iter()
        .enumerate()
        .map(|(r, entry)| match entry {
            serde_json::Value::String(s) => vec![named(s); spec.n_groups()],
            serde_json::Value::Object(m) => {
                let counts =
                    (r, m.len(), m.get("gather").and_then(|v| v.as_u64()), m.get("bits").and_then(|v| v.as_u64()));
                assert_eq!(counts, (4, 2, Some(12), Some(20)));
                (0..spec.n_groups())
                    .map(|g| if g < 12 { AccessEncoding::Gather } else { AccessEncoding::Bits })
                    .collect()
            }
            other => panic!("unexpected plan entry {:?}", other),
        })
        .collect()
}

/// The emission of the best kernels without the three rewrites: merged hash, mirrored index,
/// the index-bit plan (`flow90.json`) or the path-bit plan with path bits.
fn best(path: bool) -> ProblemSpec {
    let m = ProblemSpec {
        rounds: 16,
        index_form: IndexForm::Mirrored,
        merge_hash_stages: true,
        values_only: false,
        ..Default::default()
    };
    if path {
        ProblemSpec { access_plan: Some(path_flow90_plan(&m)), select_bit_source: SelectBitSource::Path, ..m }
    } else {
        ProblemSpec { access_plan: Some(flow90_plan(&m)), ..m }
    }
}

fn mirrored(rounds: usize, cached: CachedSelect, depth: u32) -> ProblemSpec {
    ProblemSpec {
        rounds,
        index_form: IndexForm::Mirrored,
        cached_select: cached,
        tree_reduce_max_depth: depth,
        values_only: false,
        ..Default::default()
    }
}

fn encoding(spec: &ProblemSpec, r: usize, g: usize) -> AccessEncoding {
    spec.access_encoding(r, spec.round_depth(r), g)
}

/// Sites the emitter rewrites for `t` in `spec`, counted from the plan.
fn expected_sites(spec: &ProblemSpec, t: TransformKind) -> usize {
    let groups = spec.n_groups();
    let pairs = |pred: &dyn Fn(usize, usize) -> bool| {
        (0..spec.rounds).map(|r| (0..groups).filter(|&g| pred(r, g)).count()).sum::<usize>()
    };
    // An update n' = multiply_add(n, 2, bit) of a known index (mirrored form).
    let madd_update = |r: usize| {
        let d = spec.round_depth(r);
        spec.index_form == IndexForm::Mirrored && d >= 1 && d != spec.forest_height
    };
    let final_sites = if !spec.values_only && madd_update(spec.rounds - 1) { groups } else { 0 };
    let pushdown = |mode: SelectXorPushdown| {
        let s = ProblemSpec { select_xor_pushdown: mode, ..spec.clone() };
        pairs(&|r, g| {
            encoding(&s, r, g)
                .cached_select()
                .map_or(false, |m| s.select_xor_pushdown_applies(Some(r), s.round_depth(r), m))
        })
    };
    match t {
        ReassociateGatherXor => pairs(&|r, g| encoding(spec, r, g) == AccessEncoding::Gather),
        IndexEarlyFinal => final_sites,
        IndexEarlyFirstGather => {
            final_sites
                + pairs(&|r, g| {
                    r >= 1
                        && madd_update(r - 1)
                        && encoding(spec, r, g) == AccessEncoding::Gather
                        && encoding(spec, r - 1, g) != AccessEncoding::Gather
                })
        }
        SelectXorPushdownFirstPass => pushdown(SelectXorPushdown::FirstPass),
        SelectXorPushdownAll => pushdown(SelectXorPushdown::All),
        other => panic!("{:?} is not a critical-path transform", other),
    }
}

/// `expected_sites`, with 0 for a rule the flag of which is an error on `spec`.
fn expected_sites_or_none(spec: &ProblemSpec, t: TransformKind) -> usize {
    if with_flags(spec, &[t]).check_critical_path_options().is_err() {
        return 0;
    }
    expected_sites(spec, t)
}

/// `spec` without the flags the three rules stand for.
fn without_flags(spec: &ProblemSpec) -> ProblemSpec {
    ProblemSpec {
        reassociate_gather_xor: false,
        index_early_terms: IndexEarlyTerms::None,
        select_xor_pushdown: SelectXorPushdown::None,
        ..spec.clone()
    }
}

fn apply(p: SsaProgram, spec: &ProblemSpec, t: TransformKind) -> (SsaProgram, usize, String) {
    let (q, outcome) = apply_transform_with(p, t, Some(spec.batch_size), Some(spec.n_nodes)).unwrap();
    assert!(outcome.refused.is_none(), "{:?} refused: {:?}", t, outcome.refused);
    (q, outcome.sites, outcome.summary)
}

/// Whether the raw programs (before dead code elimination) were equal too.
struct Parity {
    raw_exact: bool,
    program: Vec<String>,
}

/// The gate: apply `transforms` in order to the emission of `spec` without the three flags,
/// and compare with the emission with the flags the transforms stand for, op for op (VRegs
/// renamed by first appearance, region ids dropped) after dead code elimination. Every other
/// option of `spec` is the same on both sides. Site counts must be the plan's.
fn check(spec: &ProblemSpec, transforms: &[TransformKind], label: &str) -> Parity {
    let base = without_flags(spec);
    let mut p = raw_program(&base);
    let mut summaries = Vec::new();
    for &t in transforms {
        let (q, sites, summary) = apply(p, &base, t);
        assert_eq!(sites, expected_sites(&base, t), "{} {:?}: sites of {:?}\n{}", label, transforms, t, summary);
        p = q;
        summaries.push(summary);
    }
    let flags = with_flags(&base, transforms);
    flags.check_critical_path_options().unwrap_or_else(|e| panic!("{}: {}", label, e));
    let emitted = raw_program(&flags);
    let (raw_diff, _) = first_difference(&canonical_ops(&p), &canonical_ops(&emitted));
    let (mut a, mut b) = (dce(&p), dce(&emitted));
    let stale = stale_alternatives(&mut a, &mut b);
    let (diff, leaked) = first_difference(&canonical_ops(&a), &canonical_ops(&b));
    if let Some(d) = diff {
        panic!("{} {:?}: after DCE: {}\n{}", label, transforms, d, summaries.join("\n"));
    }
    assert!(leaked.is_empty(), "{} {:?}: label differences on ops {:?}", label, transforms, leaked);
    eprintln!(
        "{} {:?}: identical after DCE ({} ops); raw {}; stale alternatives in the emission: {:?}\n  {}",
        label,
        transforms.iter().map(|t| t.as_str()).collect::<Vec<_>>(),
        a.ops.len(),
        if raw_diff.is_none() {
            "identical".to_string()
        } else {
            format!("differs: {}", raw_diff.as_deref().unwrap_or(""))
        },
        stale,
        summaries.join("\n  ")
    );
    Parity { raw_exact: raw_diff.is_none(), program: canonical_ops(&a) }
}

fn permutations(ts: &[TransformKind]) -> Vec<Vec<TransformKind>> {
    if ts.len() <= 1 {
        return vec![ts.to_vec()];
    }
    let mut out = Vec::new();
    for i in 0..ts.len() {
        let mut rest = ts.to_vec();
        let first = rest.remove(i);
        for mut p in permutations(&rest) {
            p.insert(0, first);
            out.push(p);
        }
    }
    out
}

/// Every order of `set` reproduces the emission with all of its flags, and gives one program.
fn check_all_orders(spec: &ProblemSpec, set: &[TransformKind], label: &str) {
    let programs: Vec<(Vec<TransformKind>, Vec<String>)> =
        permutations(set).into_iter().map(|order| (order.clone(), check(spec, &order, label).program)).collect();
    for (order, ops) in &programs[1..] {
        assert!(ops == &programs[0].1, "{}: order {:?} differs from {:?}", label, order, programs[0].0);
    }
}

// ----------------------------------------------------------------------------
// Parity with the flag emission
// ----------------------------------------------------------------------------

#[test]
fn test_gather_xor_parity() {
    // The default emission gathers from depth 4; so do the others.
    for rounds in [6, 16] {
        let d = ProblemSpec { rounds, values_only: false, ..Default::default() };
        check(&d, &[ReassociateGatherXor], &format!("{}r default", rounds));
        check(
            &ProblemSpec { merge_hash_stages: true, ..d.clone() },
            &[ReassociateGatherXor],
            &format!("{}r merged", rounds),
        );
        check(&mirrored(rounds, CachedSelect::Standard, 3), &[ReassociateGatherXor], &format!("{}r mirrored", rounds));
        check(&mirrored(rounds, CachedSelect::Bits, 3), &[ReassociateGatherXor], &format!("{}r mirrored bits", rounds));
    }
    // A plan that gathers at depth 1 already.
    let low = ProblemSpec { rounds: 4, tree_reduce_max_depth: 2, values_only: false, ..Default::default() };
    assert!(expected_sites(&low, ReassociateGatherXor) > 0);
    check(&low, &[ReassociateGatherXor], "4r gather from depth 3 on");
}

#[test]
fn test_gather_xor_parity_is_exact_before_dce() {
    // Nothing dies and no constant is created: the raw programs are equal too.
    let p = check(
        &ProblemSpec { rounds: 6, values_only: false, ..Default::default() },
        &[ReassociateGatherXor],
        "6r default",
    );
    assert!(p.raw_exact);
}

#[test]
fn test_index_early_parity() {
    for t in [IndexEarlyFinal, IndexEarlyFirstGather] {
        // 6 rounds end at depth 5 after gathering at 4 and 5; 16 rounds end at depth 4 after
        // the wrap; 4 rounds end at a cached depth (no gather at all with depth 4 cached).
        for rounds in [4, 6, 16] {
            for (mode, name) in [
                (CachedSelect::Standard, "standard"),
                (CachedSelect::Bits, "bits"),
                (CachedSelect::BitsFlow, "bits-flow"),
            ] {
                for depth in [3, 4] {
                    let spec = mirrored(rounds, mode, depth);
                    check(&spec, &[t], &format!("{}r mirrored {} d{}", rounds, name, depth));
                }
            }
        }
        check(
            &ProblemSpec { merge_hash_stages: true, ..mirrored(16, CachedSelect::Bits, 3) },
            &[t],
            "16r mirrored bits merged",
        );
    }
}

#[test]
fn test_select_xor_parity() {
    for t in [SelectXorPushdownFirstPass, SelectXorPushdownAll] {
        for rounds in [4, 16] {
            for (mode, name) in [(CachedSelect::Bits, "bits"), (CachedSelect::BitsFlow, "bits-flow")] {
                for depth in [3, 4] {
                    for form in [IndexForm::ZeroBased, IndexForm::Mirrored] {
                        let spec = ProblemSpec { index_form: form, ..mirrored(rounds, mode, depth) };
                        check(&spec, &[t], &format!("{}r {:?} {} d{}", rounds, form, name, depth));
                    }
                }
            }
        }
    }
}

#[test]
fn test_first_pass_and_all_differ_only_after_the_wrap() {
    let spec = mirrored(16, CachedSelect::BitsFlow, 3);
    let (first, all) = (expected_sites(&spec, SelectXorPushdownFirstPass), expected_sites(&spec, SelectXorPushdownAll));
    // Rounds 1 to 3 in the first pass, 12 to 14 after the wrap.
    assert_eq!((first, all), (3 * 32, 6 * 32));
    // Up to the wrap the two are the same rule.
    let short = mirrored(8, CachedSelect::BitsFlow, 3);
    let a = check(&short, &[SelectXorPushdownFirstPass], "8r first-pass").program;
    let b = check(&short, &[SelectXorPushdownAll], "8r all").program;
    assert!(a == b);
}

#[test]
fn test_best_kernel_configurations_each_rule() {
    for (path, name) in [(false, "flow90 index"), (true, "path_flow90 path")] {
        let spec = best(path);
        for t in [
            ReassociateGatherXor,
            IndexEarlyFinal,
            IndexEarlyFirstGather,
            SelectXorPushdownFirstPass,
            SelectXorPushdownAll,
        ] {
            check(&spec, &[t], name);
        }
    }
}

#[test]
fn test_best_kernel_configurations_all_three_in_any_order() {
    // The rewrites of the 1,012 (path) and 1,033 (index) kernels.
    let set = [ReassociateGatherXor, IndexEarlyFinal, SelectXorPushdownFirstPass];
    for (path, name) in [(false, "flow90 index"), (true, "path_flow90 path")] {
        let spec = best(path);
        assert_eq!(expected_sites(&spec, IndexEarlyFinal), 32, "{}", name);
        check_all_orders(&spec, &set, name);
    }
}

#[test]
fn test_second_settings_together_in_any_order() {
    let set = [ReassociateGatherXor, IndexEarlyFirstGather, SelectXorPushdownAll];
    for (path, name) in [(false, "flow90 index"), (true, "path_flow90 path")] {
        check_all_orders(&best(path), &set, name);
    }
    check_all_orders(&mirrored(6, CachedSelect::BitsFlow, 3), &set, "6r mirrored bits-flow");
}

#[test]
fn test_rules_find_nothing_where_the_flags_are_errors() {
    // No mirrored index: no update n' = 2n + bit under a SUB.
    let zero_based =
        ProblemSpec { rounds: 16, cached_select: CachedSelect::Bits, values_only: false, ..Default::default() };
    for t in [IndexEarlyFinal, IndexEarlyFirstGather] {
        assert_eq!(apply(raw_program(&zero_based), &zero_based, t).1, 0);
    }
    // Mobius selection ends in a multiply_add, and so does `bits` at depth 1: no SelectChoice
    // that the round XOR reads.
    for spec in [mirrored(16, CachedSelect::Mobius, 4), mirrored(2, CachedSelect::Bits, 3)] {
        assert_eq!(apply(raw_program(&spec), &spec, SelectXorPushdownAll).1, 0);
    }
    // Every access cached: nothing gathers.
    let cached = mirrored(4, CachedSelect::Bits, 3);
    assert_eq!(apply(raw_program(&cached), &cached, ReassociateGatherXor).1, 0);
    // Already rewritten by the flags: nothing left.
    let spec = best(true);
    let flagged = ProblemSpec {
        reassociate_gather_xor: true,
        index_early_terms: IndexEarlyTerms::FirstGather,
        select_xor_pushdown: SelectXorPushdown::All,
        ..spec.clone()
    };
    for t in [ReassociateGatherXor, IndexEarlyFirstGather, SelectXorPushdownAll] {
        assert_eq!(apply(raw_program(&flagged), &flagged, t).1, 0, "{:?}", t);
    }
}

// ----------------------------------------------------------------------------
// Outputs
// ----------------------------------------------------------------------------

/// `before` and `after` compute the same final indices and values, and `before` the reference's.
fn assert_same_outputs(before: &SsaProgram, after: &SsaProgram, spec: &ProblemSpec, label: &str) {
    let seeds = [1u64, 7, 12345];
    let (b, a) = (outputs(before, spec, &seeds), outputs(after, spec, &seeds));
    for (k, ((b_out, expected), (a_out, _))) in b.iter().zip(&a).enumerate() {
        assert_eq!(b_out, expected, "{}: the input program disagrees with the reference (seed {})", label, seeds[k]);
        assert_eq!(a_out, b_out, "{}: outputs differ (seed {})", label, seeds[k]);
    }
}

#[test]
fn test_rules_preserve_outputs() {
    let all = [
        ReassociateGatherXor,
        IndexEarlyFinal,
        IndexEarlyFirstGather,
        SelectXorPushdownFirstPass,
        SelectXorPushdownAll,
    ];
    // 13 rounds: past the wrap (height 10), so `all` and `first-pass` differ, and the last
    // round is at depth 1 (a final site); batch 32 keeps the interpreter fast.
    let small = |mode| ProblemSpec { batch_size: 32, ..mirrored(13, mode, 3) };
    for (label, spec) in [("13r bits", small(CachedSelect::Bits)), ("13r bits-flow", small(CachedSelect::BitsFlow))] {
        let p = raw_program(&spec);
        let mut together = clone_program(&p);
        for t in all {
            let (q, sites, _) = apply(clone_program(&p), &spec, t);
            assert!(sites > 0, "{} {:?}", label, t);
            assert_same_outputs(&p, &q, &spec, &format!("{} {:?}", label, t));
            together = apply(together, &spec, t).0;
        }
        assert_same_outputs(&p, &together, &spec, &format!("{} all rules", label));
    }
}

#[test]
fn test_select_xor_leaves_standard_selection_alone() {
    // Standard selection XORs the deferred constant into the selected node (`sel ^ K`) and the
    // round XOR reads that. `sel ^ K` is an XOR of a SelectChoice only it reads, but its other
    // operand is a broadcast, not the round value: not a site (the flag is an error here).
    let spec = ProblemSpec { rounds: 13, batch_size: 32, values_only: false, ..Default::default() };
    assert!(ProblemSpec { select_xor_pushdown: SelectXorPushdown::All, ..spec.clone() }
        .check_critical_path_options()
        .is_err());
    let p = raw_program(&spec);
    let (found, rejected) = sites(&SelectXorRule { rounds: SelectXorRounds::All }, &p);
    assert!(found.is_empty());
    // Rounds 1 to 3 and 12, one `sel ^ K` per group.
    assert_eq!(rejected.iter().filter(|r| r.contains("the other operand is a broadcast")).count(), 4 * spec.n_groups());
    for t in [SelectXorPushdownFirstPass, SelectXorPushdownAll] {
        let (q, n, _) = apply(clone_program(&p), &spec, t);
        assert_eq!(n, 0, "{:?}", t);
        assert!(canonical_ops(&q) == canonical_ops(&p));
    }
}

#[test]
fn test_every_rule_applied_twice_finds_no_site_the_second_time() {
    let all = [
        ReassociateGatherXor,
        IndexEarlyFinal,
        IndexEarlyFirstGather,
        SelectXorPushdownFirstPass,
        SelectXorPushdownAll,
    ];
    // 13 rounds: select rounds before and after the wrap, gathers, a final site.
    for (label, mode) in
        [("standard", CachedSelect::Standard), ("bits", CachedSelect::Bits), ("bits-flow", CachedSelect::BitsFlow)]
    {
        let spec = ProblemSpec { batch_size: 32, ..mirrored(13, mode, 3) };
        for t in all {
            let (once, first, _) = apply(raw_program(&spec), &spec, t);
            assert_eq!(first, expected_sites_or_none(&spec, t), "{} {:?}", label, t);
            let before = canonical_ops(&once);
            let (twice, second, summary) = apply(once, &spec, t);
            assert_eq!(second, 0, "{} {:?}: second application\n{}", label, t, summary);
            assert!(canonical_ops(&twice) == before, "{} {:?}", label, t);
        }
        // And each rule after all the others have run.
        let mut p = raw_program(&spec);
        for t in all {
            p = apply(p, &spec, t).0;
        }
        for t in all {
            assert_eq!(apply(clone_program(&p), &spec, t).1, 0, "{} {:?} after all rules", label, t);
        }
    }
}

#[test]
fn test_older_rules_after_these_give_the_same_program() {
    use TransformKind::{HashMerge, MirrorIndex, PruneIndex, SelectBitsPath};
    // R16 and R18 do not depend on the index form, so they can run before or after the rules
    // that change it; either order must give one program, with the outputs kept.
    let mine = [ReassociateGatherXor, SelectXorPushdownAll];
    let base = ProblemSpec {
        rounds: 6,
        batch_size: 32,
        cached_select: CachedSelect::Bits,
        values_only: false,
        ..Default::default()
    };
    for older in
        [vec![HashMerge, MirrorIndex, SelectBitsPath], vec![PruneIndex, HashMerge], vec![SelectBitsPath, MirrorIndex]]
    {
        let run = |order: Vec<TransformKind>| {
            let mut p = raw_program(&base);
            for t in order {
                let (q, n, _) = apply(p, &base, t);
                assert!(n > 0, "{:?}", t);
                p = q;
            }
            p
        };
        let after = run(mine.iter().chain(&older).copied().collect());
        let before = run(older.iter().chain(&mine).copied().collect());
        let (diff, _) = first_difference(&canonical_ops(&dce(&after)), &canonical_ops(&dce(&before)));
        assert!(diff.is_none(), "{:?} after {:?}: {}", older, mine, diff.unwrap());
        assert_same_outputs(&raw_program(&base), &after, &base, &format!("{:?} after these rules", older));
    }
}

// ----------------------------------------------------------------------------
// Perturbed input: rejected with named reasons, never miscompiled
// ----------------------------------------------------------------------------

fn graph(p: &SsaProgram) -> SsaGraph<'_> {
    SsaGraph::new(&p.ops, &p.vector_group_lanes)
}

fn sites<R: Rule>(rule: &R, p: &SsaProgram) -> (Vec<R::Site>, Vec<String>) {
    let g = graph(p);
    let (mut ok, mut rejected) = (Vec::new(), Vec::new());
    for proposal in rule.propose(&g) {
        match rule.match_site(&g, &proposal) {
            Ok(s) => ok.push(s),
            Err(e) => rejected.push(e.0),
        }
    }
    (ok, rejected)
}

/// A dead vector ADD reading `v` twice, appended to `p` (an extra reader of `v`).
fn add_reader(p: &mut SsaProgram, v: VReg) {
    let dest = VReg::vector(p.vreg_count);
    p.vreg_count += 1;
    let id = p.ops.len();
    p.ops.push(SsaOp::new(id, Engine::Valu, Opcode::Add, Some(dest), vec![Operand::VReg(v), Operand::VReg(v)]));
    p.vreg_def.insert(dest, id);
}

fn small() -> ProblemSpec {
    ProblemSpec { batch_size: 32, ..mirrored(6, CachedSelect::BitsFlow, 3) }
}

#[test]
fn test_gather_xor_rejects_a_node_xor_with_another_reader() {
    let spec = small();
    let mut p = raw_program(&spec);
    let (found, _) = sites(&GatherXorRule, &p);
    assert_eq!(found.len(), expected_sites(&spec, ReassociateGatherXor));
    let x = p.ops[found[0].inner].dest.unwrap();
    add_reader(&mut p, x);
    let (after, rejected) = sites(&GatherXorRule, &p);
    assert_eq!(after.len(), found.len() - 1);
    assert_eq!(rejected.iter().filter(|r| r.contains("other readers")).count(), 1);
    let (q, report) = apply_gather_xor(clone_program(&p), &GatherXorRule, |_| true).unwrap();
    assert_eq!(report.n_sites(), found.len() - 1);
    assert_same_outputs(&p, &q, &spec, "extra reader");
}

#[test]
fn test_gather_xor_uses_left_operand_when_right_has_another_reader() {
    let mut p = raw_program(&small());
    let (found, _) = sites(&GatherXorRule, &p);
    let left = p.ops[found[0].inner].dest.unwrap();
    let right = p.ops[found[1].inner].dest.unwrap();
    // Move the left value's only reader to the end, where both inner XORs are available.
    let old = found[0].xor;
    p.ops[old].srcs = p.ops[found[0].inner].srcs.clone();
    add_reader(&mut p, left);
    let outer = p.ops.len() - 1;
    p.ops[outer].opcode = Opcode::Xor;
    p.ops[outer].srcs[1] = Operand::VReg(right);
    let (after, _) = sites(&GatherXorRule, &p);
    let site = after.iter().find(|s| s.xor == outer).expect("left inner is removable");
    assert_eq!(site.inner, found[0].inner);
    assert_eq!(site.inner_pos, 0);
}

#[test]
fn test_gather_xor_needs_a_gathered_operand() {
    // The cached levels' node values are selects and constants, never loads lane by lane:
    // with every level cached there is no site, although every round XORs a node in.
    let spec = ProblemSpec { batch_size: 32, ..mirrored(4, CachedSelect::Standard, 3) };
    let p = raw_program(&spec);
    let (found, rejected) = sites(&GatherXorRule, &p);
    assert!(found.is_empty());
    assert!(rejected.iter().all(|r| r.contains("no operand is a gathered node")), "{:?}", rejected);
    // A node vector one of whose lanes is not written by a load is not a gather.
    let spec = small();
    let mut p = raw_program(&spec);
    let (found, _) = sites(&GatherXorRule, &p);
    let lane = p.vector_group_lanes[&found[0].node][0];
    let load = p.ops.iter().position(|o| o.dest == Some(lane)).unwrap();
    let addr = p.ops[load].srcs[0].clone();
    let op = &mut p.ops[load];
    op.engine = Engine::Alu;
    op.opcode = Opcode::Add;
    op.srcs = vec![addr.clone(), addr];
    op.mem_loc = None;
    assert_eq!(sites(&GatherXorRule, &p).0.len(), found.len() - 1);
}

#[test]
fn test_gather_xor_rejects_kept_live_and_traced_intermediates() {
    let spec = small();
    let base = raw_program(&spec);
    let (found, _) = sites(&GatherXorRule, &base);
    let x = base.ops[found[0].inner].dest.unwrap();
    let mut kept = clone_program(&base);
    let last = kept.ops.len() - 1;
    kept.ops[last].keep_live = Some(vec![x]);
    assert!(sites(&GatherXorRule, &kept).1.iter().any(|r| r.contains("kept live")));
    let mut traced = clone_program(&base);
    traced.ops[found[0].inner].trace_id = Some("t".into());
    assert!(sites(&GatherXorRule, &traced).1.iter().any(|r| r.contains("trace id")));
    for p in [kept, traced] {
        let (_, report) = apply_gather_xor(p, &GatherXorRule, |_| true).unwrap();
        assert_eq!(report.n_sites(), found.len() - 1);
    }
}

#[test]
fn test_index_early_needs_the_multiplier_two() {
    let spec = small();
    let rule = IndexEarlyRule { sites: IndexEarlySites::FirstGather };
    let mut p = raw_program(&spec);
    let (found, _) = sites(&rule, &p);
    assert_eq!(found.len(), expected_sites(&spec, IndexEarlyFirstGather));
    // V - (1 * p + b) is not V - (2p + b): another multiplier is no site.
    let g = graph(&p);
    let one = p.ops.iter().filter_map(|o| o.dest).find(|&d| d.is_vector() && g.broadcast_const(d) == Some(1)).unwrap();
    let update = found[0].update;
    let two =
        p.ops[update].srcs.iter().position(|s| s.as_vreg().map_or(false, |v| g.broadcast_const(v) == Some(2))).unwrap();
    drop(g);
    p.ops[update].srcs[two] = Operand::VReg(one);
    let (after, rejected) = sites(&rule, &p);
    assert_eq!(after.len(), found.len() - 1);
    assert!(rejected.iter().any(|r| r.contains("constant 2")));
}

#[test]
fn test_index_early_site_kinds_are_read_from_the_ops() {
    use super::critical_path::IndexEarlyKind;
    let spec = small();
    let p = raw_program(&spec);
    let n = spec.n_groups();
    // 6 rounds, depth 3 cached: every group gathers first in round 4 (after the update of
    // round 3) and again in round 5 (not a first gather); the final conversion follows.
    let (found, rejected) = sites(&IndexEarlyRule { sites: IndexEarlySites::FirstGather }, &p);
    assert_eq!(found.iter().filter(|s| s.kind == IndexEarlyKind::FirstGather).count(), n);
    assert_eq!(found.iter().filter(|s| s.kind == IndexEarlyKind::Final).count(), n);
    assert_eq!(rejected.iter().filter(|r| r.contains("not a first gather")).count(), n);
    let (found, rejected) = sites(&IndexEarlyRule { sites: IndexEarlySites::Final }, &p);
    assert!(found.iter().all(|s| s.kind == IndexEarlyKind::Final) && found.len() == n);
    assert_eq!(rejected.iter().filter(|r| r.contains("not rewritten by index-early-final")).count(), n);
    // The same sites without the emitter's tags.
    let mut bare = clone_program(&p);
    for op in &mut bare.ops {
        op.region = None;
        op.source_info = None;
    }
    let tagged: Vec<usize> =
        sites(&IndexEarlyRule { sites: IndexEarlySites::FirstGather }, &p).0.iter().map(|s| s.sub).collect();
    let untagged: Vec<usize> =
        sites(&IndexEarlyRule { sites: IndexEarlySites::FirstGather }, &bare).0.iter().map(|s| s.sub).collect();
    assert_eq!(tagged, untagged);
}

#[test]
fn test_index_early_drops_a_dead_reader_of_the_update_it_kills() {
    let spec = small();
    let rule = IndexEarlyRule { sites: IndexEarlySites::Final };
    let mut p = raw_program(&spec);
    let (found, _) = sites(&rule, &p);
    // The last update dies with the rewrite; an op that was already dead and reads it goes too.
    let n = p.ops[found[0].update].dest.unwrap();
    add_reader(&mut p, n);
    let (q, report) = apply_index_early(clone_program(&p), &rule, |_| true).unwrap();
    assert_eq!(report.n_sites(), found.len());
    assert_eq!(report.surgery.cascaded.len(), found.len());
    assert_eq!(report.surgery.dropped_dead, 1);
    assert!(q.ops.iter().all(|o| o.dest != Some(n)));
    assert_same_outputs(&p, &q, &spec, "dead reader of the update");
}

#[test]
fn test_index_early_rejects_a_traced_or_kept_live_update_per_site() {
    let spec = small();
    let rule = IndexEarlyRule { sites: IndexEarlySites::Final };
    let base = raw_program(&spec);
    let (found, _) = sites(&rule, &base);
    let update = found[0].update;
    let n = base.ops[update].dest.unwrap();
    // The last update dies with the rewrite of its only reader: a traced or kept-live one makes
    // that site (not the whole rule) a rejection.
    let mut traced = clone_program(&base);
    traced.ops[update].trace_id = Some("t".into());
    add_reader(&mut traced, n);
    let mut kept = clone_program(&base);
    let last = kept.ops.len() - 1;
    kept.ops[last].keep_live = Some(vec![n]);
    for (p, reason) in [(traced, "the index update carries a trace id"), (kept, "kept live")] {
        assert_eq!(sites(&rule, &p).1.iter().filter(|r| r.contains(reason)).count(), 1, "{}", reason);
        let (q, report) = apply_index_early(clone_program(&p), &rule, |_| true).unwrap();
        assert!(report.refused.is_none(), "{:?}", report.refused);
        assert_eq!(report.n_sites(), found.len() - 1);
        assert!(q.ops.iter().any(|o| o.dest == Some(n)));
        assert_same_outputs(&p, &q, &spec, reason);
    }
    // An update with another reader does not die: traced or not, the site is rewritten.
    let mut read = clone_program(&base);
    add_reader(&mut read, n);
    let extra_value = read.ops.last().unwrap().dest.unwrap();
    let sub = found[0].sub;
    let mut store = read.ops[graph(&read).readers(sub)[0]].clone();
    let stored_value = read.ops[sub].dest.unwrap();
    let value = store.srcs.iter_mut().find(|s| s.as_vreg() == Some(stored_value)).unwrap();
    *value = Operand::VReg(extra_value);
    store.id = read.ops.len();
    read.ops.push(store);
    read.ops[update].trace_id = Some("t".into());
    let (_, report) = apply_index_early(read, &rule, |_| true).unwrap();
    assert!(report.refused.is_none());
    assert_eq!(report.n_sites(), found.len());
}

/// Append a dead binary vector op to `p`; returns its VReg.
fn append(p: &mut SsaProgram, opcode: Opcode, a: VReg, b: VReg) -> VReg {
    let dest = VReg::vector(p.vreg_count);
    p.vreg_count += 1;
    let id = p.ops.len();
    p.ops.push(SsaOp::new(id, Engine::Valu, opcode, Some(dest), vec![Operand::VReg(a), Operand::VReg(b)]));
    p.vreg_def.insert(dest, id);
    dest
}

#[test]
fn test_gather_xor_overlapping_and_degenerate_sites_are_rejected_per_site() {
    let spec = small();
    let base = raw_program(&spec);
    let (found, _) = sites(&GatherXorRule, &base);
    let (n1, n2, k, v) = (found[0].node, found[1].node, found[0].k, found[0].val);
    // x = n1 ^ k; r = n2 ^ x; r2 = v ^ r. Site A (at r) removes x and replaces r; site B (at r2)
    // removes r and reads x: only one of them can be applied.
    let mut p = clone_program(&base);
    let x = append(&mut p, Opcode::Xor, n1, k);
    let r = append(&mut p, Opcode::Xor, n2, x);
    append(&mut p, Opcode::Xor, v, r);
    assert_eq!(sites(&GatherXorRule, &p).0.len(), found.len() + 2);
    let (q, report) = apply_gather_xor(clone_program(&p), &GatherXorRule, |_| true).unwrap();
    assert!(report.refused.is_none());
    assert_eq!(report.n_sites(), found.len() + 1);
    assert_eq!(report.rejections.iter().filter(|(r, _)| r.contains("overlaps")).map(|(_, n)| n).sum::<usize>(), 1);
    assert_same_outputs(&p, &q, &spec, "overlapping sites");
    // r = x ^ x.
    let mut p = clone_program(&base);
    let x = append(&mut p, Opcode::Xor, n1, k);
    append(&mut p, Opcode::Xor, x, x);
    let (ok, rejected) = sites(&GatherXorRule, &p);
    assert_eq!(ok.len(), found.len());
    assert_eq!(rejected.iter().filter(|r| r.contains("same value")).count(), 1);
    let (q, report) = apply_gather_xor(clone_program(&p), &GatherXorRule, |_| true).unwrap();
    assert_eq!(report.n_sites(), found.len());
    assert_same_outputs(&p, &q, &spec, "x ^ x");
}

#[test]
fn test_select_xor_overlapping_and_degenerate_sites_are_rejected_per_site() {
    let spec = small();
    let rule = SelectXorRule { rounds: SelectXorRounds::All };
    let base = raw_program(&spec);
    let (found, _) = sites(&rule, &base);
    // A copy of a top select, read only by the appended ops.
    let copy_select = |p: &mut SsaProgram| {
        let mut op = p.ops[found[0].select].clone();
        let dest = VReg::vector(p.vreg_count);
        op.sub_temp_vreg = op.sub_temp_vreg.map(|_| VReg::vector(p.vreg_count + 1));
        p.vreg_count += 2;
        op.id = p.ops.len();
        op.dest = Some(dest);
        p.vreg_def.insert(dest, op.id);
        p.ops.push(op);
        dest
    };
    // r = s ^ s.
    let mut p = clone_program(&base);
    let s = copy_select(&mut p);
    append(&mut p, Opcode::Xor, s, s);
    let (ok, rejected) = sites(&rule, &p);
    assert_eq!(ok.len(), found.len());
    assert_eq!(rejected.iter().filter(|r| r.contains("same value")).count(), 1);
    // r = s1 ^ s2 with both selects read by r only; r2 = s3 ^ r is not a site (r is no select),
    // but r reads s1 as its value while a second site could remove it: s1 ^ s2 is one site.
    let mut p = clone_program(&base);
    let (s1, s2) = (copy_select(&mut p), copy_select(&mut p));
    append(&mut p, Opcode::Xor, s1, s2);
    let (q, report) = apply_select_xor(clone_program(&p), &rule, |_| true).unwrap();
    assert!(report.refused.is_none());
    assert_eq!(report.n_sites(), found.len() + 1);
    assert_same_outputs(&p, &q, &spec, "select ^ select");
    // Only the left select can be removed once the right select has another reader.
    let xor = p.ops.len() - 1;
    add_reader(&mut p, s2);
    let (matches, _) = sites(&rule, &p);
    let site = matches.iter().find(|s| s.xor == xor).unwrap();
    assert_eq!(p.ops[site.select].dest, Some(s1));
}

#[test]
fn test_select_xor_rejects_a_select_with_another_reader() {
    let spec = small();
    let rule = SelectXorRule { rounds: SelectXorRounds::All };
    let mut p = raw_program(&spec);
    let (found, _) = sites(&rule, &p);
    assert_eq!(found.len(), expected_sites(&spec, SelectXorPushdownAll));
    let s = p.ops[found[0].select].dest.unwrap();
    add_reader(&mut p, s);
    let (after, rejected) = sites(&rule, &p);
    assert_eq!(after.len(), found.len() - 1);
    assert_eq!(rejected.iter().filter(|r| r.contains("the select has other readers")).count(), 1);
    let (q, report) = apply_select_xor(clone_program(&p), &rule, |_| true).unwrap();
    assert_eq!(report.n_sites(), found.len() - 1);
    assert_same_outputs(&p, &q, &spec, "extra reader");
}

#[test]
fn test_select_xor_first_pass_reads_only_the_round_label() {
    // 13 rounds at height 10: rounds 1 to 3 before the wrap, 12 after it.
    let spec = ProblemSpec { batch_size: 32, ..mirrored(13, CachedSelect::BitsFlow, 3) };
    let p = raw_program(&spec);
    let n = spec.n_groups();
    let first = SelectXorRule { rounds: SelectXorRounds::FirstPass { forest_height: spec.forest_height } };
    let all = SelectXorRule { rounds: SelectXorRounds::All };
    let (found, rejected) = sites(&first, &p);
    assert_eq!(found.len(), 3 * n);
    assert!(found.iter().all(|s| s.round.map_or(false, |r| r <= 10)));
    assert_eq!(rejected.iter().filter(|r| r.contains("after the first pass")).count(), n);
    assert_eq!(sites(&all, &p).0.len(), 4 * n);
    // Without labels `all` finds the same sites and `first-pass` rewrites none (it does not
    // guess the round).
    let mut bare = clone_program(&p);
    for op in &mut bare.ops {
        op.region = None;
        op.source_info = None;
    }
    let tagged: Vec<usize> = sites(&all, &p).0.iter().map(|s| s.xor).collect();
    let untagged: Vec<usize> = sites(&all, &bare).0.iter().map(|s| s.xor).collect();
    assert_eq!(tagged, untagged);
    let (found, rejected) = sites(&first, &bare);
    assert!(found.is_empty());
    assert_eq!(rejected.iter().filter(|r| r.contains("no round label")).count(), 4 * n);
}

#[test]
fn test_select_xor_new_select_has_no_delta() {
    // bits-flow at depth 1: the top select is a leaf pair with a precomputed delta
    // (high - base). The delta does not belong to val ^ high and val ^ base.
    let spec = ProblemSpec { batch_size: 32, ..mirrored(2, CachedSelect::BitsFlow, 3) };
    let p = raw_program(&spec);
    let rule = SelectXorRule { rounds: SelectXorRounds::All };
    let (found, _) = sites(&rule, &p);
    assert_eq!(found.len(), spec.n_groups());
    assert!(found.iter().all(|s| p.ops[s.select].delta_vreg.is_some()));
    let (q, report) = apply_select_xor(clone_program(&p), &rule, |_| true).unwrap();
    assert_eq!(report.site_classes.len(), 1);
    let ((_, delta), _) = report.site_classes.iter().next().unwrap();
    assert_eq!(&delta[6..8], &[-1, 1]); // select1 replaced by select2
    let selects: Vec<&SsaOp> = q.ops.iter().filter(|o| o.opcode == Opcode::SelectChoice).collect();
    assert_eq!(selects.len(), spec.n_groups());
    assert!(selects.iter().all(|o| o.delta_vreg.is_none() && o.needs_subtraction && o.sub_temp_vreg.is_some()));
    assert_same_outputs(&p, &q, &spec, "depth-1 bits-flow");
}

#[test]
fn test_rules_refuse_non_ssa_input() {
    let spec = small();
    let mut p = raw_program(&spec);
    // A second definer of an unrelated VReg: the program is refused as a whole.
    let dup = p.ops.iter().find(|o| o.engine == Engine::Valu && o.dest.is_some()).unwrap().clone();
    p.ops.push(SsaOp { id: p.ops.len(), ..dup });
    for t in [ReassociateGatherXor, IndexEarlyFirstGather, SelectXorPushdownAll] {
        let (q, outcome) =
            apply_transform_with(clone_program(&p), t, Some(spec.batch_size), Some(spec.n_nodes)).unwrap();
        assert_eq!(outcome.sites, 0, "{:?}", t);
        assert!(
            outcome.refused.as_deref().map_or(false, |r| r.contains("more than once")),
            "{:?}: {:?}",
            t,
            outcome.refused
        );
        assert!(canonical_ops(&q) == canonical_ops(&p));
    }
}

#[test]
fn test_first_pass_needs_the_tree_size() {
    let spec = small();
    let err = apply_transform_with(raw_program(&spec), SelectXorPushdownFirstPass, Some(spec.batch_size), None)
        .err()
        .unwrap();
    assert!(err.contains("tree size"), "{}", err);
    let err =
        apply_transform_with(raw_program(&spec), SelectXorPushdownFirstPass, Some(spec.batch_size), Some(usize::MAX))
            .err()
            .unwrap();
    assert!(err.contains("representable size"), "{}", err);
    let err = apply_transform_with(raw_program(&spec), SelectXorPushdownFirstPass, Some(spec.batch_size), Some(10))
        .err()
        .unwrap();
    assert!(err.contains("not a full binary tree"), "{}", err);
}

#[test]
fn test_first_pass_rejects_height_mismatch_before_emission() {
    let mut config = crate::kernel_builder::config::KernelConfig::default();
    config.spec.forest_height = 3;
    config.spec.n_nodes = 2047;
    config.compiler.transforms.push(SelectXorPushdownFirstPass);
    assert!(config.check_transforms().unwrap_err().contains("forest height"));
    config.spec.forest_height = 10;
    assert!(config.check_transforms().is_ok());
}

#[test]
fn test_transform_names_round_trip() {
    for t in TransformKind::ALL {
        assert_eq!(TransformKind::from_str(t.as_str()), Ok(t));
    }
    let err = TransformKind::from_str("nope").unwrap_err();
    assert!(err.contains("'reassociate-gather-xor'") && err.contains("'select-xor-pushdown-all'"), "{}", err);
}

#[test]
fn test_early_branch_bit_matches_the_hash_tail_without_tags() {
    use super::critical_path::{apply_early_branch_bit, EarlyBranchBitRule};

    let spec = small();
    let mut baseline = raw_program(&spec);
    for op in &mut baseline.ops {
        op.region = None;
    }
    let (rewritten, report) = apply_early_branch_bit(clone_program(&baseline), |_| true).unwrap();
    assert!(report.n_sites() > 0);
    assert_same_outputs(&baseline, &rewritten, &spec, "untagged early branch bit");
    let (_, second) = apply_early_branch_bit(rewritten, |_| true).unwrap();
    assert_eq!(second.n_sites(), 0);

    let graph = graph(&baseline);
    let candidate = EarlyBranchBitRule
        .propose(&graph)
        .into_iter()
        .find(|p| EarlyBranchBitRule.match_site(&graph, p).is_ok())
        .unwrap();
    let (shift, mask) = {
        let bit = &graph.ops[candidate.ops[0]];
        let hash = graph.def_op(bit.srcs[0].as_vreg().unwrap()).unwrap();
        let shift = hash
            .srcs
            .iter()
            .filter_map(|s| graph.def_index(s.as_vreg()?))
            .find(|&i| graph.ops[i].opcode == Opcode::Shr)
            .unwrap();
        (shift, bit.srcs[1].clone())
    };
    drop(graph);
    baseline.ops[shift].srcs[1] = mask;
    let graph = self::graph(&baseline);
    assert!(EarlyBranchBitRule.match_site(&graph, &candidate).is_err());
}

fn uniform_tail_fixture(derived: bool, mixed_width_mask: bool) -> (SsaProgram, VReg) {
    use crate::kernel_builder::config::HASH_STAGES;
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion};

    let mut emit = SsaEmitContext::new();
    let zero = emit.reserve_zero_vreg();
    let literal = |emit: &mut SsaEmitContext, value| {
        let scalar = emit.emit_const_choice(value);
        emit.emit_vbroadcast(scalar)
    };
    let (mask, multiplier, shift) = if derived {
        let scalar = if mixed_width_mask { emit.emit_const_choice(1) } else { zero };
        let vector = emit.emit_vbroadcast(scalar);
        let one = emit.emit_valu(if mixed_width_mask { Opcode::And } else { Opcode::Eq }, vector, vector);
        // Match the tuned setup, which emits this instruction directly instead
        // of going through the width-checking arithmetic emitter.
        emit.ops[emit.vreg_def[&one]].srcs = vec![Operand::VReg(scalar), Operand::VReg(scalar)];
        let two = emit.emit_valu(Opcode::Add, one, one);
        let three = emit.emit_valu(Opcode::Add, one, two);
        let nine = emit.emit_valu(Opcode::Mul, three, three);
        let sixteen = emit.emit_valu(Opcode::Shl, two, three);
        (one, nine, sixteen)
    } else {
        (literal(&mut emit, 1), literal(&mut emit, 9), literal(&mut emit, 16))
    };
    let offset = literal(&mut emit, HASH_STAGES[4].1);
    emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, 8));
    let input = emit.emit_vload(zero);
    let stage = emit.emit_fma(input, multiplier, offset);
    let high = emit.emit_valu(Opcode::Shr, stage, shift);
    let hash = emit.emit_valu(Opcode::Xor, stage, high);
    let bit = emit.emit_valu(Opcode::And, hash, mask);
    let selected = emit.emit_vselect(bit, hash, input);
    let lane = emit.decompose_vector(bit)[0];
    emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, 2));
    let looked_up = emit.emit_load(lane);
    let addresses = [8, 16, 24].map(|addr| emit.emit_const_choice(addr));
    for (offset, addr, value) in [(8, addresses[0], hash), (16, addresses[1], selected)] {
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, offset, 8));
        emit.emit_vstore(addr, value);
    }
    emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 24));
    emit.emit_store(addresses[2], looked_up);
    (
        SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        },
        mask,
    )
}

#[test]
fn test_early_branch_bit_lowers_derived_uniform_hash_tail() {
    use super::critical_path::{apply_early_branch_bit, apply_early_select_bit};
    use super::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::config::HASH_STAGES;
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};

    let (original, _) = uniform_tail_fixture(false, false);
    let (derived, _) = uniform_tail_fixture(true, false);
    let (retained, report) = apply_early_branch_bit(clone_program(&derived), |_| false).unwrap();
    assert!(report.refused.is_none() && report.n_sites() == 0);
    assert_eq!(canonical_ops(&derived), canonical_ops(&retained));
    let (forced_load, report) = apply_early_branch_bit(clone_program(&derived), |_| true).unwrap();
    assert!(report.refused.is_none());
    assert_eq!(report.n_sites(), 1);
    let (forced_select, report) = apply_early_select_bit(derived, |_| true).unwrap();
    assert!(report.refused.is_none());
    assert_eq!(report.n_sites(), 1);

    for (name, program) in
        [("literal", original), ("retained", retained), ("load", forced_load), ("select", forced_select)]
    {
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_greedy_pipeline(true).unwrap();
        let lowered = ctx.lowered_ops.as_ref().unwrap();
        for first in [0, 1, u32::MAX, 1 << 31] {
            let input = [first, 99, 2, 0xDEAD_BEEF, 4, 5, 6, 7];
            let mut memory = vec![0; 25];
            memory[..8].copy_from_slice(&input);
            let mut expected = memory.clone();
            for (i, x) in input.into_iter().enumerate() {
                let stage = x.wrapping_mul(9).wrapping_add(HASH_STAGES[4].1 as u32);
                let hash = stage ^ (stage >> 16);
                expected[8 + i] = hash;
                expected[16 + i] = if hash & 1 == 1 { hash } else { x };
            }
            expected[24] = input[(expected[8] & 1) as usize];
            replay_lowered_fixture(lowered, &mut memory);
            assert_eq!(memory, expected, "{name} {first}");
        }
        eprintln!("R19 {name}: {} cycles", ctx.final_metrics.cycles);
    }
}

#[test]
fn test_early_branch_bit_refuses_mixed_width_facts_and_malformed_ownership() {
    use super::critical_path::apply_early_branch_bit;

    let (mixed, _) = uniform_tail_fixture(true, true);
    let (_, report) = apply_early_branch_bit(mixed, |_| true).unwrap();
    assert_eq!(report.n_sites(), 0);
    assert!(report.rejections.contains_key("not an AND of a unique value with a uniform 1"));

    let (mut malformed, mask) = uniform_tail_fixture(true, false);
    let scalar_writer = malformed.ops.iter().find_map(|op| op.dest.filter(|v| v.is_scalar())).unwrap();
    malformed.vector_group_lanes.insert(mask, vec![scalar_writer]);
    let (_, report) = apply_early_branch_bit(malformed, |_| true).unwrap();
    assert_eq!(report.n_sites(), 0);
    assert!(report.refused.unwrap().contains("lane written twice"));

    let (mut out_of_order, mask) = uniform_tail_fixture(true, false);
    let mask_index = out_of_order.vreg_def[&mask];
    let definition = out_of_order.ops.remove(mask_index);
    out_of_order.ops.push(definition);
    let (_, report) = apply_early_branch_bit(out_of_order, |_| true).unwrap();
    assert!(report.refused.unwrap().contains("before its definition"));
}

fn faulting_tail_fixture(absorbed: bool, shared: bool) -> SsaProgram {
    use crate::kernel_builder::config::HASH_STAGES;
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion};

    let mut emit = SsaEmitContext::new();
    let zero = emit.reserve_zero_vreg();
    let bad_addr = emit.emit_const_choice(40);
    emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, 40, 8));
    let fault = emit.emit_vload(bad_addr);
    let all_zero = emit.emit_vbroadcast(zero);
    let nine_scalar = emit.emit_const_choice(9);
    let nine = emit.emit_vbroadcast(nine_scalar);
    let (input, multiplier) = if absorbed {
        let absorbed = emit.emit_valu(Opcode::And, fault, all_zero);
        let multiplier = emit.emit_valu(Opcode::Add, nine, absorbed);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, 8));
        (emit.emit_vload(zero), multiplier)
    } else {
        // A separate control keeps the fault as a genuine input of both the
        // original hash and the replacement, which can safely be selected.
        (fault, nine)
    };
    let bias_scalar = emit.emit_const_choice(HASH_STAGES[4].1);
    let bias = emit.emit_vbroadcast(bias_scalar);
    let shift_scalar = emit.emit_const_choice(16);
    let shift = emit.emit_vbroadcast(shift_scalar);
    let one = emit.emit_const_choice(1);
    let mask = emit.emit_vbroadcast(one);
    let stage = emit.emit_fma(input, multiplier, bias);
    let high = emit.emit_valu(Opcode::Shr, stage, shift);
    let hash = emit.emit_valu(Opcode::Xor, stage, high);
    let bit = emit.emit_valu(Opcode::And, hash, mask);
    let selected = emit.emit_vselect(bit, input, all_zero);
    let first_lane = emit.decompose_vector(bit)[0];
    emit.set_next_mem_loc(MemLocation::word_in(MemRegion::Header, 0, 2));
    let looked_up = emit.emit_load(first_lane);
    let select_out = emit.emit_const_choice(8);
    emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, 8, 8));
    emit.emit_vstore(select_out, selected);
    let load_out = emit.emit_const_choice(24);
    emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 24));
    emit.emit_store(load_out, looked_up);
    if shared {
        let shared_out = emit.emit_const_choice(16);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, 16, 8));
        emit.emit_vstore(shared_out, fault);
    }
    SsaProgram {
        ops: emit.ops,
        vreg_def: emit.vreg_def,
        vreg_count: emit.next_vreg_id,
        const_alternatives: emit.const_alternatives,
        zero_vreg: emit.zero_vreg,
        vector_group_lanes: emit.vector_group_lanes,
    }
}

#[test]
fn test_early_bit_preserves_faults_and_their_live_dependencies() {
    use super::interp;
    use super::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};

    for transform in [TransformKind::EarlyBranchBit, TransformKind::EarlySelectBit] {
        for (absorbed, shared) in [(true, false), (true, true), (false, true)] {
            let original = faulting_tail_fixture(absorbed, shared);
            let expected_sites = usize::from(!absorbed);
            let (rewritten, outcome) = apply_transform_with(clone_program(&original), transform, None, None).unwrap();
            assert_eq!(outcome.sites, expected_sites);
            assert!(outcome.refused.is_none());
            if absorbed {
                assert_eq!(canonical_ops(&original), canonical_ops(&rewritten));
            }

            let mut rejected_input = vec![0; 32];
            let original_fault = interp::run(&original, &mut rejected_input).unwrap_err();
            assert!(original_fault.contains("addresses 40..48"));
            let mut rejected_input = vec![0; 32];
            assert!(interp::run(&rewritten, &mut rejected_input).unwrap_err().contains("addresses 40..48"));

            let mut config = PipelineConfig::default();
            config.compiler.enable_valu_shift = false;
            config.compiler.transforms = vec![transform];
            let mut ctx = PipelineContext::new(clone_program(&original), config);
            ctx.run_greedy_pipeline(true).unwrap();
            assert_eq!(
                ctx.transform_sites.iter().find(|(name, _)| name == transform.as_str()).map(|(_, sites)| *sites),
                Some(expected_sites)
            );
            let lowered = ctx.lowered_ops.as_ref().unwrap();
            let fault = std::panic::catch_unwind(|| replay_lowered_fixture(lowered, &mut [0; 32])).unwrap_err();
            let fault = fault
                .downcast_ref::<String>()
                .map(String::as_str)
                .or_else(|| fault.downcast_ref::<&str>().copied())
                .unwrap();
            assert!(fault.contains("index out of bounds") && fault.contains("40"), "{fault}");

            let mut expected: Vec<u32> = (0..48).collect();
            let mut actual = expected.clone();
            interp::run(&original, &mut expected).unwrap();
            replay_lowered_fixture(lowered, &mut actual);
            assert_eq!(actual, expected);
        }
    }
}

// ----------------------------------------------------------------------------
// R28: hash-tail-fold
// ----------------------------------------------------------------------------

use super::critical_path::{apply_hash_tail_fold, HashTailFoldRule};
use crate::kernel_builder::config::STAGE5_XOR_CONST;

/// Values-only programs: the output values agree with the reference and between the programs.
fn assert_same_values(before: &SsaProgram, after: &SsaProgram, spec: &ProblemSpec, label: &str) {
    let seeds = [1u64, 7, 12345];
    let (b, a) = (outputs(before, spec, &seeds), outputs(after, spec, &seeds));
    for (k, ((b_out, expected), (a_out, _))) in b.iter().zip(&a).enumerate() {
        assert_eq!(
            b_out.1, expected.1,
            "{}: the input program disagrees with the reference (seed {})",
            label, seeds[k]
        );
        assert_eq!(a_out.1, b_out.1, "{}: values differ (seed {})", label, seeds[k]);
    }
}

/// Values-only output contract: the last round's lazy hash word is read by the final restore
/// only (its branch bit is emitted but dead), so every group has one site; nothing else in the
/// program has the shape. The raw program (before dead code elimination) is what the pipeline
/// hands the rule.
#[test]
fn test_hash_tail_fold_sites_are_the_final_restores() {
    let spec = ProblemSpec { values_only: true, ..small() };
    let p = raw_program(&spec);
    let (found, rejected) = sites(&HashTailFoldRule, &p);
    assert_eq!(found.len(), spec.n_groups(), "rejections: {:?}", rejected);
    let k = STAGE5_XOR_CONST;
    for s in &found {
        assert_eq!(graph(&p).broadcast_const(s.k), Some(k));
        let late = graph(&p).def_op(s.late).unwrap();
        assert_eq!(late.opcode, Opcode::Shr);
    }
    let (q, report) = apply_hash_tail_fold(clone_program(&p), &HashTailFoldRule, |_| true).unwrap();
    assert!(report.refused.is_none(), "{:?}", report.refused);
    assert_eq!(report.n_sites(), spec.n_groups());
    // Same live op count; the dead branch bits that read the removed lazy words are dropped.
    assert_eq!(dce(&q).ops.len(), dce(&p).ops.len(), "same op count after dead code elimination");
    assert_same_values(&p, &q, &spec, "hash-tail-fold");
    // Applied twice: the folded form has no lazy word left to fold.
    let (again, _) = sites(&HashTailFoldRule, &q);
    assert!(again.is_empty());
}

/// Full output: the final index needs the last branch bit, so the lazy word has two readers
/// and the rule rewrites nothing.
#[test]
fn test_hash_tail_fold_respects_the_sole_reader_guard() {
    let spec = small();
    assert!(!spec.values_only);
    let p = dce(&raw_program(&spec));
    let (found, rejected) = sites(&HashTailFoldRule, &p);
    assert!(found.is_empty(), "{} sites", found.len());
    assert!(rejected.iter().any(|r| r.contains("sole-reader guard")));
}

// ----------------------------------------------------------------------------
// Affine displacement on emitted programs
// ----------------------------------------------------------------------------

/// `affine-displacement` on real emissions (a small default one, a small mirrored bits one,
/// and the two best-kernel emissions). None of them has a site today (the emitter writes no
/// constant-factor FMA of a translated input), so the rule must return each unchanged. If an
/// emitter change creates sites, update the count: the folded program must keep its outputs.
#[test]
fn test_affine_displacement_on_emitted_programs() {
    let small = ProblemSpec { rounds: 2, batch_size: 16, ..Default::default() };
    let cases = [
        ("2r default", small, 0),
        ("4r mirrored bits", mirrored(4, CachedSelect::Bits, 3), 0),
        ("flow90 index", best(false), 0),
        ("path_flow90 path", best(true), 0),
    ];
    for (label, spec, sites) in cases {
        let before = raw_program(&spec);
        let (after, report) = super::affine_displacement::apply(clone_program(&before)).unwrap();
        assert_eq!((report.n_sites(), report.refused.as_deref()), (sites, None), "{label}");
        if sites == 0 {
            assert!(canonical_ops(&after) == canonical_ops(&before), "{label}: no site but the program changed");
        } else {
            assert_same_outputs(&before, &after, &spec, label);
        }
    }
}
