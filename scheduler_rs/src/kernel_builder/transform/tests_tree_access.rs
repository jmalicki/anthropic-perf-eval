//! Tests of the `tree-access` transform (`TransformKind::TreeAccess`): the kernel builder
//! emits the canonical program with every alternative built next to each site, and
//! `TransformPass` selects the planned ones. The result must be the program the emitter writes
//! for the same plan (`ProblemSpec::access_plan`, `--emission-plan`), op for op after the
//! renumbering of `canonical_ops`: alone, and followed by `hash-merge`, `select-bits-path`
//! and `values-only`. Configurations it cannot serve are errors before anything is built.

use super::cost::canonical_plan;
use super::tests::{canonical_ops, emitted_program, first_difference, flow90_plan};
use super::tests_index::{dce, stale_alternatives};
use super::tests_interp::outputs;
use crate::kernel_builder::config::{
    AccessEncoding, CachedSelect, CompilerConfig, IndexEarlyTerms, IndexForm, KernelConfig, ProblemSpec,
    SelectBitSource, SelectXorPushdown, TransformKind,
};
use crate::kernel_builder::pipeline::passes::TransformPass;
use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
use crate::kernel_builder::{SsaProgram, SsaTickTockKernelBuilder};

/// Mirrored index, 16 rounds; hash merge and bit source as given.
fn context(batch_size: usize, merge: bool, bits: SelectBitSource) -> ProblemSpec {
    ProblemSpec {
        rounds: 16,
        batch_size,
        merge_hash_stages: merge,
        index_form: IndexForm::Mirrored,
        select_bit_source: bits,
        values_only: false,
        ..Default::default()
    }
}

fn kernel_config(
    spec: &ProblemSpec,
    plan: Option<&[Vec<AccessEncoding>]>,
    transforms: &[TransformKind],
) -> KernelConfig {
    KernelConfig {
        spec: spec.clone(),
        compiler: CompilerConfig {
            transforms: transforms.to_vec(),
            transform_access_plan: plan.map(|p| p.to_vec()),
            transform_batch_size: Some(spec.batch_size),
            transform_n_nodes: Some(spec.n_nodes),
            ..Default::default()
        },
    }
}

/// The program after `TransformPass`, built as the kernel builder's scheduling entry points
/// build it, and the sites each transform reported.
fn transformed(
    spec: &ProblemSpec,
    plan: &[Vec<AccessEncoding>],
    transforms: &[TransformKind],
) -> Result<(SsaProgram, Vec<(String, usize)>), String> {
    let config = kernel_config(spec, Some(plan), transforms);
    config.check_transforms()?;
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let program = builder.build();
    let pipeline = PipelineConfig { compiler: builder.config.compiler.clone(), ..Default::default() };
    let mut ctx = PipelineContext::new(program, pipeline);
    ctx.tree_access = builder.take_tree_access_transform_input();
    ctx.run_pass(&TransformPass)?;
    let sites = ctx.transform_sites.clone();
    Ok((
        SsaProgram {
            ops: ctx.ops,
            vreg_def: ctx.vreg_def,
            vreg_count: ctx.vreg_count,
            const_alternatives: ctx.const_alternatives,
            zero_vreg: ctx.zero_vreg,
            vector_group_lanes: ctx.vector_group_lanes,
        },
        sites,
    ))
}

/// How a transformed program compares with the emitted one.
#[derive(Debug, PartialEq, Eq)]
enum Parity {
    /// Op for op after dead code elimination and the renumbering of `canonical_ops`.
    Identical,
    /// As `Identical` once each constant's ALU-derived alternatives are recomputed for the
    /// constants before it (`stale` constants changed), and up to the emitter's leaked
    /// variable-type label on `leaked` ops (the allowances of `tests_index::check_parity` for
    /// the rules that follow tree-access).
    UpToConstAlternatives { stale: usize, leaked: usize },
}

/// Compare `[tree-access] + later` on the emission of `base` with the emission of `target`
/// under the plan.
fn parity(
    base: &ProblemSpec,
    target: &ProblemSpec,
    plan: &[Vec<AccessEncoding>],
    later: &[TransformKind],
    label: &str,
) -> Parity {
    let mut transforms = vec![TransformKind::TreeAccess];
    transforms.extend_from_slice(later);
    let (program, sites) = transformed(base, plan, &transforms).unwrap_or_else(|e| panic!("{}: {}", label, e));
    assert_eq!(sites.len(), transforms.len(), "{}: one entry per transform", label);
    let (mut a, mut b) = (dce(&program), emitted_program(target, plan));
    // Plain equality of the printed programs: `first_difference` tolerates the leaked label.
    let exact = canonical_ops(&a) == canonical_ops(&b);
    eprintln!(
        "{} {:?}: {} ops (emitted {}), sites {:?}, exact: {}",
        label,
        transforms,
        a.ops.len(),
        b.ops.len(),
        sites,
        exact
    );
    if exact {
        return Parity::Identical;
    }
    let stale = stale_alternatives(&mut a, &mut b);
    let (diff, leaked) = first_difference(&canonical_ops(&a), &canonical_ops(&b));
    if let Some(d) = diff {
        panic!("{} {:?}: programs differ: {}", label, transforms, d);
    }
    Parity::UpToConstAlternatives { stale: stale.len(), leaked: leaked.len() }
}

/// `docs/emission_plans/path_flow90.json`, read from the file.
fn path_flow90_plan(spec: &ProblemSpec) -> Vec<Vec<AccessEncoding>> {
    use AccessEncoding::*;
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../docs/emission_plans/path_flow90.json");
    let file: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let access = file["access"].as_array().unwrap();
    assert_eq!(access.len(), spec.rounds);
    access
        .iter()
        .enumerate()
        .map(|(r, entry)| match entry {
            serde_json::Value::String(s) => vec![AccessEncoding::from_str(s).unwrap(); spec.n_groups()],
            // serde_json does not keep key order; the file's one mixed round is 12 groups
            // gathering, then 20 bits.
            serde_json::Value::Object(m) => {
                let counts =
                    (r, m.len(), m.get("gather").and_then(|v| v.as_u64()), m.get("bits").and_then(|v| v.as_u64()));
                assert_eq!(counts, (4, 2, Some(12), Some(20)));
                (0..spec.n_groups()).map(|g| if g < 12 { Gather } else { Bits }).collect()
            }
            other => panic!("unexpected plan entry {:?}", other),
        })
        .collect()
}

/// The plan that spells out `--cached-select MODE` with the default depth limit 3.
fn flag_plan(spec: &ProblemSpec, e: AccessEncoding) -> Vec<Vec<AccessEncoding>> {
    (0..spec.rounds)
        .map(|r| vec![if spec.round_depth(r) <= 3 { e } else { AccessEncoding::Gather }; spec.n_groups()])
        .collect()
}

/// The emitter's program for flags (no plan), after dead code elimination.
fn flag_program(spec: &ProblemSpec) -> SsaProgram {
    let config = KernelConfig {
        spec: spec.clone(),
        ..KernelConfig::new(spec.forest_height, spec.n_nodes, spec.batch_size, spec.rounds)
    };
    dce(&SsaTickTockKernelBuilder::new(config).build())
}

// ----------------------------------------------------------------------------
// Parity with --emission-plan
// ----------------------------------------------------------------------------

#[test]
fn test_tree_access_transform_reproduces_the_flag_emission() {
    // Plans that spell out what `--cached-select bits|bits-flow|mobius` chooses: the
    // transformed program is the plan's emission and the flags' emission.
    for (e, mode) in [
        (AccessEncoding::Bits, CachedSelect::Bits),
        (AccessEncoding::BitsFlow, CachedSelect::BitsFlow),
        (AccessEncoding::Mobius, CachedSelect::Mobius),
    ] {
        for bits in [SelectBitSource::Index, SelectBitSource::Path] {
            let spec = context(256, true, bits);
            let plan = flag_plan(&spec, e);
            let label = format!("{:?} {:?}", e, bits);
            assert_eq!(parity(&spec, &spec, &plan, &[], &label), Parity::Identical, "{}", label);
            let (program, _) = transformed(&spec, &plan, &[TransformKind::TreeAccess]).unwrap();
            let by_flags = flag_program(&ProblemSpec { cached_select: mode, ..spec.clone() });
            let (diff, _) = first_difference(&canonical_ops(&program), &canonical_ops(&by_flags));
            assert!(canonical_ops(&program) == canonical_ops(&by_flags), "{}: against the flags: {:?}", label, diff);
        }
    }
}

#[test]
fn test_tree_access_transform_with_the_canonical_plan_is_the_gather_emission() {
    // Nothing selects: every alternative is removed again, and the transform says so.
    let spec = context(256, true, SelectBitSource::Index);
    let plan = canonical_plan(&spec);
    assert_eq!(parity(&spec, &spec, &plan, &[], "canonical"), Parity::Identical);
    let (_, sites) = transformed(&spec, &plan, &[TransformKind::TreeAccess]).unwrap();
    assert_eq!(sites, vec![("tree-access".to_string(), 0)]);
}

#[test]
fn test_tree_access_transform_reproduces_flow90() {
    let spec = context(256, true, SelectBitSource::Index);
    let plan = flow90_plan(&spec);
    assert_eq!(parity(&spec, &spec, &plan, &[], "flow90"), Parity::Identical);
    // Rounds 1-3 and 12-14 select in all 32 groups, round 4 in 15: 207 of the 256 sites.
    let (_, sites) = transformed(&spec, &plan, &[TransformKind::TreeAccess]).unwrap();
    assert_eq!(sites, vec![("tree-access".to_string(), 6 * 32 + 15)]);
}

#[test]
fn test_tree_access_transform_reproduces_path_flow90() {
    // Path bits from the emitter's option (the alternatives are built reading the bits).
    let spec = context(256, true, SelectBitSource::Path);
    let plan = path_flow90_plan(&spec);
    assert_eq!(parity(&spec, &spec, &plan, &[], "path_flow90"), Parity::Identical);
}

#[test]
fn test_tree_access_transform_composes_with_the_rules_after_it() {
    // The best kernels' context is merged hash + mirrored index + a plan (+ path bits). The
    // mirrored index must come from the emitter (see the refusals below); hash merge and the
    // path bits can be transforms after tree-access, in either order.
    use TransformKind::*;
    let merged_index = context(256, true, SelectBitSource::Index);
    let merged_path = context(256, true, SelectBitSource::Path);
    let plain_index = context(256, false, SelectBitSource::Index);
    let plain_path = context(256, false, SelectBitSource::Path);
    let mut results = Vec::new();
    for (name, plan) in [("flow90", flow90_plan(&merged_index)), ("path_flow90", path_flow90_plan(&merged_index))] {
        for (base, target, later) in [
            (&plain_index, &merged_index, vec![HashMerge]),
            (&merged_index, &merged_path, vec![SelectBitsPath]),
            (&plain_path, &merged_path, vec![HashMerge]),
            (&plain_index, &merged_path, vec![HashMerge, SelectBitsPath]),
            (&plain_index, &merged_path, vec![SelectBitsPath, HashMerge]),
        ] {
            let label = format!("{} then {:?}", name, later);
            results.push((label.clone(), parity(base, target, &plan, &later, &label)));
        }
    }
    for (label, p) in &results {
        eprintln!("{}: {:?}", label, p);
    }
    // select-bits-path after tree-access: the emission, op for op. With hash-merge anywhere
    // after it: the emission except for one op's variable-type label, the label the merged
    // emission leaks onto the next op it writes and the rewrite does not (`first_difference`
    // in tests.rs; the same single difference hash-merge has without tree-access).
    for (label, p) in &results {
        let expected = if label.contains("HashMerge") {
            Parity::UpToConstAlternatives { stale: 0, leaked: 1 }
        } else {
            Parity::Identical
        };
        assert_eq!(*p, expected, "{}", label);
    }
}

#[test]
fn test_tree_access_transform_then_values_only() {
    let base = context(32, true, SelectBitSource::Index);
    let target = ProblemSpec { values_only: true, ..base.clone() };
    let mut plan = canonical_plan(&base);
    plan[2] = vec![AccessEncoding::Mobius, AccessEncoding::Bits, AccessEncoding::Gather, AccessEncoding::BitsFlow];
    plan[15] = vec![AccessEncoding::BitsFlow, AccessEncoding::Bits, AccessEncoding::Gather, AccessEncoding::Gather];
    assert_eq!(parity(&base, &target, &plan, &[TransformKind::ValuesOnly], "values-only after"), Parity::Identical);
    // The emitter's own values_only under the transform.
    assert_eq!(parity(&target, &target, &plan, &[], "values_only emitted"), Parity::Identical);
}

#[test]
fn test_tree_access_transform_keeps_the_outputs() {
    // The transformed program computes the reference outputs (concrete interpreter).
    let spec = context(32, true, SelectBitSource::Index);
    let mut plan = canonical_plan(&spec);
    plan[1] = vec![AccessEncoding::Bits; 4];
    plan[3] = vec![AccessEncoding::Mobius, AccessEncoding::Bits, AccessEncoding::Gather, AccessEncoding::BitsFlow];
    plan[4] = vec![AccessEncoding::Gather, AccessEncoding::Gather, AccessEncoding::BitsFlow, AccessEncoding::Bits];
    plan[14] = vec![AccessEncoding::BitsFlow; 4];
    let (program, _) = transformed(&spec, &plan, &[TransformKind::TreeAccess, TransformKind::SelectBitsPath]).unwrap();
    let seeds = [5u64, 77, 31337];
    for (k, (got, expected)) in outputs(&program, &spec, &seeds).iter().enumerate() {
        assert_eq!(got, expected, "seed {}", seeds[k]);
    }
}

#[test]
fn test_tree_access_transform_schedules_like_the_emission_plan() {
    // Through the builder's greedy entry point (what the binding calls): same cycles, ops and
    // peak as the emitter's plan, and the transform's sites are reported.
    let spec = context(32, true, SelectBitSource::Index);
    let mut plan = canonical_plan(&spec);
    plan[2] = vec![AccessEncoding::Mobius, AccessEncoding::Bits, AccessEncoding::Gather, AccessEncoding::BitsFlow];
    plan[4] = vec![AccessEncoding::Gather, AccessEncoding::Gather, AccessEncoding::BitsFlow, AccessEncoding::BitsFlow];
    plan[13] = vec![AccessEncoding::Bits; 4];
    let by_transform = SsaTickTockKernelBuilder::new(kernel_config(&spec, Some(&plan), &[TransformKind::TreeAccess]))
        .build_and_schedule()
        .unwrap();
    let emitted_spec = ProblemSpec { access_plan: Some(plan.clone()), ..spec.clone() };
    let by_plan = SsaTickTockKernelBuilder::new(kernel_config(&emitted_spec, None, &[])).build_and_schedule().unwrap();
    assert_eq!(
        (by_transform.cycles, by_transform.ops.len(), by_transform.address_result.peak_live),
        (by_plan.cycles, by_plan.ops.len(), by_plan.address_result.peak_live)
    );
    assert_eq!(by_transform.transform_sites, vec![("tree-access".to_string(), 3 + 2 + 4)]);
}

// ----------------------------------------------------------------------------
// Refusals: nothing is applied twice, and nothing is silently ignored
// ----------------------------------------------------------------------------

#[test]
fn test_tree_access_transform_configuration_errors() {
    use TransformKind::*;
    let spec = context(32, true, SelectBitSource::Index);
    let plan = flag_plan(&spec, AccessEncoding::Bits);
    let err = |spec: &ProblemSpec, plan: Option<&[Vec<AccessEncoding>]>, transforms: &[TransformKind]| -> String {
        kernel_config(spec, plan, transforms).check_transforms().expect_err("must be refused")
    };
    assert!(kernel_config(&spec, Some(&plan), &[TreeAccess, HashMerge]).check_transforms().is_ok());
    assert!(kernel_config(&spec, None, &[HashMerge]).check_transforms().is_ok());
    // The plan and the transform come together.
    assert!(err(&spec, None, &[TreeAccess]).contains("needs a plan"));
    assert!(err(&spec, Some(&plan), &[HashMerge]).contains("without --transform tree-access"));
    // First, once.
    assert!(err(&spec, Some(&plan), &[HashMerge, TreeAccess]).contains("before every other transform"));
    assert!(err(&spec, Some(&plan), &[TreeAccess, TreeAccess]).contains("once"));
    // The emitter must not choose the same sites.
    for emitter in [
        ProblemSpec { access_plan: Some(plan.clone()), ..spec.clone() },
        ProblemSpec { cached_select: CachedSelect::Bits, ..spec.clone() },
        ProblemSpec { tree_reduce_max_depth: 4, depth4_select_after_wrap_only: true, ..spec.clone() },
    ] {
        assert!(err(&emitter, Some(&plan), &[TreeAccess]).contains("chosen twice"));
    }
    // Zero-based index, also when mirror-index would follow.
    let zero_based = ProblemSpec { index_form: IndexForm::ZeroBased, ..spec.clone() };
    assert!(err(&zero_based, Some(&plan), &[TreeAccess]).contains("--index-form mirrored"));
    assert!(err(&zero_based, Some(&plan), &[TreeAccess, MirrorIndex]).contains("--index-form mirrored"));
    // ... and with the mirrored index from the emitter, mirror-index would rewrite nothing.
    assert!(err(&spec, Some(&plan), &[TreeAccess, MirrorIndex])
        .contains("cannot be combined with --transform mirror-index"));
    assert!(err(&spec, Some(&plan), &[TreeAccess, HashMerge, MirrorIndex]).contains("cannot be combined"));
    // The critical-path rewrites are emitter options the alternatives are built without.
    for emitter in [
        ProblemSpec { reassociate_gather_xor: true, ..spec.clone() },
        ProblemSpec { index_early_terms: IndexEarlyTerms::Final, ..spec.clone() },
        ProblemSpec { select_xor_pushdown: SelectXorPushdown::FirstPass, ..spec.clone() },
    ] {
        assert!(err(&emitter, Some(&plan), &[TreeAccess]).contains("R16 to R18"));
    }
    // The plan is checked like an emission plan.
    let mut bad = plan.clone();
    bad[0] = vec![AccessEncoding::Gather; 4];
    assert!(err(&spec, Some(&bad), &[TreeAccess]).contains("depth 0"));
    bad = plan.clone();
    bad.pop();
    assert!(err(&spec, Some(&bad), &[TreeAccess]).contains("15 rounds"));
}

#[test]
fn test_tree_access_transform_needs_its_instantiation_record() {
    // A program that was not emitted for the transform (or a second application) is an
    // error, not a silent no-op.
    let spec = context(32, true, SelectBitSource::Index);
    let plan = flag_plan(&spec, AccessEncoding::Bits);
    let config = kernel_config(&spec, Some(&plan), &[TransformKind::TreeAccess]);
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let program = builder.build();
    let pipeline = PipelineConfig { compiler: builder.config.compiler.clone(), ..Default::default() };
    let mut ctx = PipelineContext::new(program, pipeline);
    let err = ctx.run_pass(&TransformPass).expect_err("no record");
    assert!(err.contains("no instantiation record"), "{}", err);
    ctx.tree_access = builder.take_tree_access_transform_input();
    ctx.run_pass(&TransformPass).unwrap();
    let err = ctx.run_pass(&TransformPass).expect_err("applied once already");
    assert!(err.contains("no instantiation record"), "{}", err);
}
