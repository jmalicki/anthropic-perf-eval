//! Synthesize bounded, width-uniform startup constant graphs for several outputs at once.

use std::collections::{BTreeMap, BTreeSet};

use super::{graph::SsaGraph, values::ValueFacts};
use crate::types::{ConstEncoding, Opcode};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Recipe {
    pub opcode: Opcode,
    pub operands: [u32; 2],
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Offer {
    pub output: u32,
    pub recipe: Recipe,
    /// A newly synthesized intermediate, or two already supplied operands.
    pub helper: Option<(u32, Recipe)>,
}

const OPS: [Opcode; 8] =
    [Opcode::Add, Opcode::Sub, Opcode::Mul, Opcode::Xor, Opcode::And, Opcode::Or, Opcode::Shl, Opcode::Shr];

/// Keep a bounded portfolio of high-fanout intermediate values. Each selected
/// value may supply any number of targets and keeps the distinct final opcodes.
const MAX_HELPERS: usize = 4;

impl Recipe {
    fn result(self) -> u32 {
        let [a, b] = self.operands;
        match self.opcode {
            Opcode::Add => a.wrapping_add(b),
            Opcode::Sub => a.wrapping_sub(b),
            Opcode::Mul => a.wrapping_mul(b),
            Opcode::Xor => a ^ b,
            Opcode::And => a & b,
            Opcode::Or => a | b,
            Opcode::Shl => a.checked_shl(b).unwrap_or(0),
            Opcode::Shr => a.checked_shr(b).unwrap_or(0),
            _ => unreachable!("constant synthesis uses only its declared finite operator set"),
        }
    }
}

fn recipes(a: u32, b: u32) -> impl Iterator<Item = (usize, Recipe)> {
    OPS.into_iter().enumerate().filter_map(move |(kind, opcode)| {
        if (a > b && matches!(opcode, Opcode::Add | Opcode::Mul | Opcode::Xor | Opcode::And | Opcode::Or))
            || (b >= 32 && matches!(opcode, Opcode::Shl | Opcode::Shr))
        {
            return None;
        }
        Some((kind, Recipe { opcode, operands: [a, b] }))
    })
}

/// Check the scalar pseudo-constant contract before deriving values from a
/// nominal tag. ALU dependencies use the scheduler's first tagged producer;
/// that producer must already have a proved scalar word of the same value.
pub(super) fn valid_literal_menus(graph: &SsaGraph, facts: &ValueFacts) -> bool {
    let mut named = BTreeMap::new();
    for op in graph.ops {
        if op.opcode == Opcode::ConstChoice {
            let Some(value) = op.dest.and_then(|dest| facts.value(graph, dest)).map(|v| v as u32) else {
                return false;
            };
            let encodings = op.const_alternatives.as_deref().unwrap_or(&[]);
            let has_arithmetic = encodings.iter().any(|encoding| encoding.alu_opcode().is_some());
            if has_arithmetic {
                let [ConstEncoding::Load, ConstEncoding::AddImm { .. }, arithmetic @ ..] = encodings else {
                    return false;
                };
                if arithmetic.iter().any(|encoding| encoding.alu_opcode().is_none()) {
                    return false;
                }
            } else if !matches!(
                encodings,
                [] | [ConstEncoding::Load]
                    | [ConstEncoding::AddImm { .. }]
                    | [ConstEncoding::Load, ConstEncoding::AddImm { .. }]
            ) {
                return false;
            }
            if !op.const_alternatives.iter().flatten().all(|encoding| match encoding {
                ConstEncoding::Load => true,
                ConstEncoding::AddImm { value: addend } => *addend as u32 == value,
                other => {
                    let proof = other.dependencies();
                    let [a, b] = proof.as_slice() else { return false };
                    let Some(opcode) = other.alu_opcode() else { return false };
                    let [a, b] = [*a, *b];
                    if opcode == Opcode::Shl && !(0..32).contains(&b) {
                        return false;
                    }
                    let supported = [a, b].into_iter().all(|word| {
                        named.get(&word).copied().flatten().is_some_and(|reg: crate::types::VReg| {
                            reg.is_scalar() && facts.value(graph, reg).is_some_and(|v| v as u32 == word as u32)
                        })
                    });
                    supported && (Recipe { opcode, operands: [a as u32, b as u32] }).result() == value
                }
            }) {
                return false;
            }
        }
        if let Some(value) = op.produces_constant {
            named.entry(value).or_insert(op.dest);
        }
    }
    true
}

/// A later target may name an earlier target's unchanged logical value.
pub(super) fn from_earlier(anchors: &BTreeSet<u32>, earlier: &BTreeSet<u32>, target: u32) -> Vec<Recipe> {
    let mut found = BTreeMap::new();
    for &a in earlier {
        for &b in anchors {
            for (kind, recipe) in recipes(a, b).chain(recipes(b, a)) {
                if recipe.result() == target {
                    found.entry(kind).or_insert(recipe);
                }
            }
        }
    }
    found.into_values().collect()
}

/// Enumerate single-issue outputs and two-issue paths from the region entry.
/// A helper must be useful to at least two distinct requested outputs. A
/// target never serves as a freshly computed helper, so alternatives cannot
/// form a dependency cycle. Operand words and results are u32 exactly.
pub(super) fn synthesize(anchors: &BTreeSet<u32>, targets: &BTreeSet<u32>) -> Vec<Offer> {
    if anchors.is_empty() || targets.is_empty() {
        return Vec::new();
    }
    let mut direct = BTreeMap::new();
    let mut helpers = BTreeMap::new();
    for &a in anchors {
        for &b in anchors {
            for (kind, recipe) in recipes(a, b) {
                let word = recipe.result();
                if targets.contains(&word) {
                    direct.entry((word, kind)).or_insert(recipe);
                } else if !anchors.contains(&word) {
                    helpers.entry(word).or_insert(recipe);
                }
            }
        }
    }

    let mut second = Vec::new();
    for (word, helper_recipe) in helpers {
        let mut users = BTreeMap::new();
        for &anchor in anchors {
            for (kind, recipe) in recipes(word, anchor).chain(recipes(anchor, word)) {
                let output = recipe.result();
                if targets.contains(&output) {
                    users.entry((output, kind)).or_insert(recipe);
                }
            }
        }
        let fanout = users.keys().map(|&(output, _)| output).collect::<BTreeSet<_>>().len();
        if fanout >= 2 {
            second.push((std::cmp::Reverse(fanout), word, helper_recipe, users));
        }
    }
    second.sort_by_key(|(fanout, word, _, _)| (*fanout, *word));

    let mut offers: Vec<_> =
        direct.into_iter().map(|((output, _), recipe)| Offer { output, recipe, helper: None }).collect();
    for (_, word, helper, users) in second.into_iter().take(MAX_HELPERS) {
        offers.extend(users.into_iter().map(|((output, _), recipe)| Offer {
            output,
            recipe,
            helper: Some((word, helper)),
        }));
    }
    offers
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preserves_independent_opcodes_and_discovers_shared_helpers() {
        let offers = synthesize(&[1, 5, 6].into(), &[7, 29, 31].into());
        assert!(offers.iter().any(|o| o.output == 7 && o.recipe.opcode == Opcode::Xor && o.helper.is_none()));
        assert!(offers.iter().any(|o| o.output == 7 && o.recipe.opcode == Opcode::Add && o.helper.is_none()));
        for target in [29, 31] {
            assert!(offers.iter().any(|o| o.output == target && o.helper.is_some_and(|(word, _)| word == 30)));
        }
        for offer in offers {
            assert_eq!(offer.recipe.result(), offer.output);
            if matches!(offer.recipe.opcode, Opcode::Shl | Opcode::Shr) {
                assert!(offer.recipe.operands[1] < 32);
            }
            if let Some((word, recipe)) = offer.helper {
                assert_eq!(recipe.result(), word);
            }
        }
    }
}

#[cfg(all(test, feature = "cpsat"))]
mod native {
    use crate::cpsat_scheduler::alt_groups::{apply_resolution, Expansion, Optional};
    use crate::cpsat_scheduler::{
        schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, SsaCpsatHints, SymmetryRows, ValuShiftMode,
    };
    use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
    use crate::kernel_builder::transform::constant_materialization::offer_shared;
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::transform::values::MemoryLayout;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::{
        ConstEncoding, EmissionPhase, Engine, MemLocation, MemRegion, Opcode, Operand, SsaOp, VReg, VarSource, VLEN,
    };

    fn fixture(cold: bool) -> PipelineContext {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let one = e.emit_const_choice(1);
        let two = e.emit_const_choice(2);
        let five = e.emit_const_choice(5);
        let six = e.emit_const_choice(6);
        let low = e.emit_const_choice(if cold { 30 } else { 28 });
        let high = e.emit_const_choice(if cold { 32 } else { 34 });
        let negative = if cold { low } else { e.emit_alu(Opcode::Add, low, two) };
        let positive = if cold { high } else { e.emit_alu(Opcode::Sub, high, two) };
        let first = e.emit_alu(Opcode::Sub, negative, one);
        let second = e.emit_alu(Opcode::Sub, positive, one);
        e.emit_store(first, five);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Tree, 21, 1));
        e.emit_store(second, six);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Tree, 23, 1));
        let program = SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        };
        let mut config = PipelineConfig::default();
        config.verbose = false;
        config.compiler.enable_valu_shift = false;
        if cold {
            config.machine.alu_slots = 1;
        }
        config.cpsat = Some(CpSatPipelineConfig {
            const_choice_mode: ConstChoiceMode::ForceLoad,
            deterministic_time_limit: Some(0.25),
            force_zero_gap: true,
            ..Default::default()
        });
        let tuning = &mut config.cpsat.as_mut().unwrap().tuning;
        tuning.workers = 1;
        tuning.random_seed = Some(0);
        tuning.objective = CpsatObjective::Makespan;
        tuning.symmetry_rows = SymmetryRows::None;
        tuning.greedy_alap_slack = None;
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_unplaced_pipeline(false).unwrap();
        ctx
    }

    fn offers(ctx: &mut PipelineContext) -> Vec<(usize, Vec<usize>)> {
        let len = ctx.ops.len();
        assert_eq!(offer_shared(ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 2);
        let expanded = Expansion::build(
            &ctx.ops,
            &ctx.alt_groups,
            &|op| op.engine == Engine::Store,
            Some(&ctx.vector_group_lanes),
        )
        .unwrap();
        let entry_word = |reg| {
            Some(reg) == ctx.zero_vreg
                || ctx.vreg_def.get(&reg).is_some_and(|id| {
                    ctx.ops.iter().any(|op| op.id == *id && matches!(op.opcode, Opcode::Const | Opcode::ConstChoice))
                })
        };
        expanded.optional[len..ctx.ops.len()]
            .iter()
            .enumerate()
            .filter_map(|(i, optional)| {
                let Some(Optional::Producer { readers }) = optional else { panic!("setup must be optional") };
                let producer = &ctx.ops[len + i];
                if !producer.reads().all(entry_word) {
                    return None;
                }
                let mut modes = vec![0; ctx.alt_groups.len()];
                for reader in readers {
                    if let Some(Optional::Impl { g, k }) = expanded.optional[*reader] {
                        if expanded.ops[*reader].reads().all(|reg| Some(reg) == producer.dest || entry_word(reg)) {
                            modes[g] = k;
                        }
                    }
                }
                modes.iter().all(|&mode| mode != 0).then_some((len + i, modes))
            })
            .collect()
    }

    #[test]
    fn common_helper_is_an_optional_producer_of_two_choices() {
        let mut ctx = fixture(false);
        let shared = offers(&mut ctx);
        assert!(!shared.is_empty());
    }

    #[test]
    fn greedy_resolution_of_dag_recipes_keeps_memory() {
        use crate::kernel_builder::pipeline::passes::resolve_alt_groups::assert_each_implementation_preserves_memory;

        // The scalar fixture writes through two computed addresses (29, 31). The second
        // address can reuse the first; both can use a newly synthesised common helper.
        // The vector fixture can replace a broadcast of 16_896 with 33 << 9.
        let greedy = |mut ctx: PipelineContext| {
            ctx.config.cpsat = None;
            ctx.config.compiler.transform_header = Some([None; VLEN]);
            ctx.config.compiler.transform_n_nodes = Some(63);
            ctx.config.compiler.transform_batch_size = Some(16);
            ctx
        };
        let memories = [vec![0; 128], vec![u32::MAX; 128]];
        let scalar = assert_each_implementation_preserves_memory(|| greedy(fixture(false)), &memories);
        for prefix in ["direct-", "shared-", "earlier-"] {
            assert!(scalar.iter().any(|name| name.starts_with(prefix)), "missing {prefix} in {scalar:?}");
        }
        let vector = assert_each_implementation_preserves_memory(|| greedy(literal_fixture().0), &memories);
        assert!(vector.contains("direct-<<"), "missing vector shift in {vector:?}");
    }

    fn literal_fixture() -> (PipelineContext, usize, usize, [VReg; 2]) {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let literal = e.emit_const_choice(16_896);
        let a = e.emit_const_choice(33);
        let b = e.emit_const_choice(9);
        let left = e.emit_vbroadcast(a);
        let right = e.emit_vbroadcast(b);
        // These are existing providers of another region and remain paid.
        for op in e.ops.iter_mut().rev().take(2) {
            op.source_info = Some(VarSource {
                round: None,
                tree_depth: None,
                iter: None,
                group: None,
                phase: EmissionPhase::LoadData,
            });
        }
        let target = e.emit_vbroadcast(literal);
        for (addr, payload) in [(24, target), (32, left), (40, right)] {
            let dest = e.emit_const_choice(addr);
            e.emit_vstore(dest, payload);
            e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Tree, addr - 8, VLEN as u32));
        }
        let literal_id = e.vreg_def[&literal];
        let target_id = e.vreg_def[&target];
        let program = SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        };
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        config.cpsat = Some(CpSatPipelineConfig::default());
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_unplaced_pipeline(false).unwrap();
        (ctx, literal_id, target_id, [left, right])
    }

    #[test]
    fn exclusive_literal_preserves_both_ports_and_offers_exact_vector_shift() {
        let (mut ctx, literal_id, target_id, [left, right]) = literal_fixture();
        assert_eq!(offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 1);
        let group = &ctx.alt_groups[0];
        assert_eq!(group.inline_ops, vec![literal_id, target_id]);
        assert_eq!(ctx.ops.iter().find(|op| op.id == literal_id).unwrap().opcode, Opcode::Const);
        let shift = group.implementations.iter().find(|arm| arm.name == "direct-<<").unwrap();
        assert_eq!(shift.ops[0].srcs, [Operand::VReg(left), Operand::VReg(right)]);
        assert!(group.implementations.iter().any(|arm| arm.name == "original-literal-flow"));
    }

    #[test]
    fn preserves_restricted_and_forced_literal_forms() {
        for restricted in [false, true] {
            let (mut ctx, literal_id, target_id, _) = literal_fixture();
            let config = ctx.config.cpsat.as_mut().unwrap();
            if restricted {
                config.tuning.choice_restrictions.fix_not.insert(literal_id.to_string(), vec!["load".into()]);
            } else {
                config.const_choice_mode = ConstChoiceMode::ForceAddImm;
            }
            assert_eq!(offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 1);
            assert_eq!(ctx.alt_groups[0].inline_ops, vec![target_id]);
            assert_eq!(ctx.ops.iter().find(|op| op.id == literal_id).unwrap().opcode, Opcode::ConstChoice);
        }
    }

    #[test]
    fn a_nominal_const_choice_tag_cannot_override_an_inexact_encoding() {
        let (mut ctx, _, _, _) = literal_fixture();
        let producer =
            ctx.ops.iter_mut().find(|op| op.produces_constant == Some(9) && op.opcode == Opcode::ConstChoice).unwrap();
        producer.const_alternatives.as_mut().unwrap().push(ConstEncoding::Mul { a_value: 33, b_value: 33 });
        assert_eq!(offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());

        let (mut ctx, _, _, _) = literal_fixture();
        let producer =
            ctx.ops.iter_mut().find(|op| op.produces_constant == Some(9) && op.opcode == Opcode::ConstChoice).unwrap();
        producer.const_alternatives.as_mut().unwrap().push(ConstEncoding::Load);
        assert_eq!(offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 0);

        let (mut ctx, _, _, _) = literal_fixture();
        let producer =
            ctx.ops.iter_mut().find(|op| op.produces_constant == Some(24) && op.opcode == Opcode::ConstChoice).unwrap();
        producer.const_alternatives.as_mut().unwrap().push(ConstEncoding::Sub { a_value: 33, b_value: 9 });
        let mut tagged_store = ctx.ops.last().unwrap().clone();
        tagged_store.id += 1;
        tagged_store.produces_constant = Some(33);
        ctx.ops.insert(0, tagged_store);
        assert_eq!(offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 0);
    }

    #[test]
    fn forced_alu_keeps_optional_vector_arithmetic_off() {
        let (mut ctx, _, _, _) = literal_fixture();
        ctx.config.compiler.enable_valu_shift = true;
        ctx.config.cpsat.as_mut().unwrap().valu_shift_mode = ValuShiftMode::ForceAlu;
        assert_eq!(offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    fn preserves_elimination_of_an_existing_broadcast_anchor() {
        let (mut ctx, _, _, [left, right]) = literal_fixture();
        ctx.config.compiler.enable_valu_shift = true;
        ctx.config.compiler.debug_ablations.enable_vbroadcast_elimination = true;
        let reader =
            ctx.ops.iter().position(|op| op.opcode == Opcode::Vstore && op.srcs[1] == Operand::VReg(right)).unwrap();
        let id = ctx.ops.last().unwrap().id + 1;
        let sum = VReg::vector(ctx.vreg_count);
        ctx.vreg_count += 1;
        ctx.vreg_def.insert(sum, id);
        ctx.ops[reader].srcs[1] = Operand::VReg(sum);
        ctx.ops.insert(
            reader,
            SsaOp::new(id, Engine::Valu, Opcode::Add, Some(sum), vec![Operand::VReg(left), Operand::VReg(right)]),
        );
        crate::kernel_builder::emit_ssa::compute_ssa_dependencies(
            &mut ctx.ops,
            &ctx.vreg_def,
            ctx.zero_vreg,
            Some(&ctx.vector_group_lanes),
        );
        assert_eq!(offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    fn protects_the_scalar_producer_of_an_eliminable_broadcast() {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let four = e.emit_const_choice(4);
        let five = e.emit_const_choice(5);
        let scalar = e.emit_alu(Opcode::Add, four, five);
        let vector = e.emit_vbroadcast(scalar);
        let sum = e.emit_valu(Opcode::Add, vector, vector);
        e.emit_store(scalar, five);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Tree, 1, 1));
        let output = e.emit_const_choice(40);
        e.emit_vstore(output, sum);
        e.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Tree, 32, VLEN as u32));
        let program = SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        };
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = true;
        config.compiler.debug_ablations.enable_vbroadcast_elimination = true;
        config.cpsat = Some(CpSatPipelineConfig::default());
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_unplaced_pipeline(false).unwrap();
        assert_eq!(offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None, None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    #[ignore = "uses deterministic native CP-SAT; run under solver slot"]
    fn constant_dag_paid_controls() {
        for cold in [false, true] {
            let mut measures = Vec::new();
            for arm in ["original", "shared", "open"] {
                let mut ctx = fixture(cold);
                let forced = match arm {
                    "original" => None,
                    "shared" => Some(offers(&mut ctx).into_iter().next().expect("shared offers")),
                    _ => {
                        offers(&mut ctx);
                        None
                    }
                };
                let shared_id = forced.as_ref().map(|(helper, _)| ctx.ops[*helper].id);
                let mut config = ctx.config.to_full_kernel_config(ctx.cpsat_scratch_budget());
                config.machine = ctx.config.machine.clone();
                let mut result = schedule_ssa_cpsat(
                    &ctx.ops,
                    config,
                    SsaCpsatHints {
                        zero_reserved: true,
                        alt_groups: Some(&ctx.alt_groups),
                        fixed_alt_choices: forced.as_ref().map(|(_, modes)| modes.as_slice()),
                        ..Default::default()
                    },
                    None,
                )
                .unwrap()
                .unwrap();
                assert_eq!(result.lb_cycles, Some(result.makespan));
                let chosen = result.alt_resolution.as_ref().map(|res| res.chosen.clone());
                if ctx.alt_groups.is_empty() {
                    for (op, &cycle) in ctx.ops.iter_mut().zip(&result.cycle_assignments) {
                        op.cycle = cycle;
                    }
                } else {
                    apply_resolution(
                        &mut ctx.ops,
                        &mut ctx.vreg_def,
                        &ctx.alt_groups,
                        Some(&ctx.vector_group_lanes),
                        &result.cycle_assignments,
                        result.alt_resolution.as_ref(),
                        &mut result.schedule_constraints,
                        &mut Vec::new(),
                    )
                    .unwrap();
                }
                if let Some(id) = shared_id {
                    assert_eq!(ctx.ops.iter().filter(|op| op.id == id).count(), 1);
                }
                ctx.final_metrics.cycles = result.makespan;
                ctx.final_decisions.const_choice_encoding = result.const_choice_encoding;
                ctx.run_pass(&AssignAddressesPass).unwrap();
                ctx.run_pass(&LowerToOpsPass).unwrap();
                let tape = ctx.lowered_ops.unwrap();
                let alu = tape.iter().filter(|op| op.engine == Engine::Alu).count();
                for seed in [1u32, 123, u32::MAX] {
                    let mut actual: Vec<_> = (0..64u32).map(|v| v.wrapping_mul(seed)).collect();
                    let mut expected = actual.clone();
                    expected[29] = 5;
                    expected[31] = 6;
                    replay_lowered_fixture(&tape, &mut actual);
                    assert_eq!(actual, expected);
                }
                eprintln!(
                    "cold={cold} {arm} chosen={chosen:?} makespan={} alu={alu} ops={} dtime={}",
                    result.makespan,
                    tape.len(),
                    result.solve_stats.unwrap().deterministic_time,
                );
                measures.push((result.makespan, alu));
            }
            assert!(measures[2].0 <= measures[0].0.min(measures[1].0));
        }
    }
}
