//! Read an already-required uniform vector lane as a scalar constant.
//!
//! The original scalar definition is replaced, not moved into the vector's
//! physical footprint. Ordinary read-group aliases make the added scalar use
//! visible to both the scheduler and allocator.

use std::collections::{BTreeMap, HashSet};

use super::address_bounds::valid_operand_kinds;
use super::graph::SsaGraph;
use super::pure_cse::{protected_registers, supported};
use super::report::{dce_counts, RuleReport};
use super::supplied_affine_select::{constant_producers, valid_constant_menus};
use super::surgery::{dce_live, Finished, Surgery};
use super::values::{reserved_zero_vector_equality, ValueFacts};
use crate::kernel_builder::SsaProgram;
use crate::types::{ConstEncoding, Engine, Opcode, Operand, VReg, VLEN};

pub(crate) fn apply(program: SsaProgram) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "resident-vector-literal", ..Default::default() };
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let zero = program.zero_vreg;
    if zero.is_some_and(|zero| {
        !zero.is_scalar()
            || graph.def_index(zero).is_some()
            || program.vector_group_lanes.iter().any(|(group, lanes)| *group == zero || lanes.contains(&zero))
    }) || program.ops.iter().any(|op| {
        matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Pause)
            || !(valid_operand_kinds(op) || reserved_zero_vector_equality(op, zero))
    }) {
        report.refused = Some("requires straight-line SSA with typed operands and genuine reserved zero".into());
        return Ok((program, report));
    }

    let facts = ValueFacts::uniform_words(&graph, zero);
    // Changing which literal survives can affect an ALU menu by numeric tag.
    // Authenticate the words before using them and keep every named scalar.
    let canonical_menus = program.ops.iter().all(|op| match (op.opcode, op.const_alternatives.as_deref()) {
        (Opcode::ConstChoice, Some([ConstEncoding::Load])) => true,
        (Opcode::ConstChoice, Some([ConstEncoding::Load, ConstEncoding::AddImm { .. }, derived @ ..])) => {
            derived.iter().all(|form| !matches!(form, ConstEncoding::Load | ConstEncoding::AddImm { .. }))
        }
        (Opcode::ConstChoice, _) => false,
        (_, None) => true,
        (_, Some(_)) => false,
    });
    if !canonical_menus
        || !valid_constant_menus(&graph, zero, &facts, &constant_producers(&graph), true)
        || program.ops.iter().any(|op| {
            op.produces_constant.is_some_and(|word| {
                !op.dest
                    .is_some_and(|dest| facts.value(&graph, dest).is_some_and(|actual| actual as u32 == word as u32))
            })
        })
    {
        report.refused = Some("requires authenticated constant encodings".into());
        return Ok((program, report));
    }
    let live = dce_live(&program.ops, &program);
    let named: HashSet<_> = program
        .ops
        .iter()
        .zip(&live)
        .filter_map(|(op, kept)| kept.then_some(op))
        .flat_map(|op| op.const_alternatives.iter().flatten().flat_map(ConstEncoding::dependencies))
        .map(|word| word as u32)
        .collect();
    let special = protected_registers(&program);
    let protected_uses: HashSet<_> =
        program.ops.iter().flat_map(|op| op.keep_live.iter().flatten().copied().chain(op.delta_vreg)).collect();
    let mut groups: BTreeMap<u32, Vec<(usize, VReg)>> = BTreeMap::new();
    for (index, op) in program.ops.iter().enumerate() {
        let Some(dest) = op.dest.filter(VReg::is_vector) else { continue };
        if !live[index]
            || op.earliest_issue.is_some()
            || op.vector_const_alternatives.is_some()
            || !(supported(op, dest) || reserved_zero_vector_equality(op, zero))
        {
            continue;
        }
        if let Some(word) = facts.value(&graph, dest) {
            groups.entry(word as u32).or_default().push((index, dest));
        }
    }

    let choices: Vec<_> = program
        .ops
        .iter()
        .enumerate()
        .filter_map(|(index, op)| {
            let (Engine::Load, Opcode::Const | Opcode::ConstChoice, Some(dest), [Operand::Imm(word)]) =
                (op.engine, op.opcode, op.dest, op.srcs.as_slice())
            else {
                return None;
            };
            let readers = graph.readers(index);
            let first = readers.iter().copied().min()?;
            if !live[index]
                || !dest.is_scalar()
                || named.contains(&(*word as u32))
                || special.contains(&dest)
                || protected_uses.contains(&dest)
                || op.trace_id.is_some()
                || op.keep_live.is_some()
                || op.live_out
                || op.mem_loc.is_some()
                || op.earliest_issue.is_some()
                || op.symmetry_hint.is_some()
                || op.select_choice_parent.is_some()
                || graph.is_kept_live(dest)
            {
                return None;
            }
            groups.get(&(*word as u32))?.iter().copied().find_map(|(donor_index, donor)| {
                if donor_index >= first {
                    return None;
                }
                let offset = graph.group_lanes(donor).map_or(Some(0), |lanes| {
                    if lanes.len() != VLEN {
                        return None;
                    }
                    // Prefer an existing explicitly read lane. This also avoids
                    // growing a different lane interval on a split schedule.
                    lanes
                        .iter()
                        .position(|&lane| {
                            graph.def_index(lane).is_none()
                                && program.ops[..first].iter().any(|op| op.reads().any(|v| v == lane))
                        })
                        .or(Some(0))
                })?;
                Some((index, dest, donor, offset))
            })
        })
        .collect();
    if choices.is_empty() {
        return Ok((program, report));
    }
    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    for &(index, original, donor, offset) in &choices {
        let lane = surgery.vector_lanes(donor)[offset];
        surgery.replace_uses(original, lane);
        surgery.remove(index);
    }
    match surgery.finish_or_refuse()? {
        Finished::Refused(program, reason) => {
            report.refused = Some(reason);
            Ok((program, report))
        }
        Finished::Done(program, edits) => {
            report.surgery = edits;
            report.sites.insert("scalar literal from a required vector", choices.len());
            if let (Ok(before), Ok(after)) = (before, dce_counts(&program)) {
                report.close(&before, &after);
            }
            Ok((program, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::transform::{interp, tests::clone_program};
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion};

    fn fixture(early_literal: bool, malformed_menu: bool, long_vector: bool) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let scalar_out = emit.emit_const_force(1);
        let vector_out = emit.emit_const_force(8);
        let literal = if malformed_menu {
            let reg = emit.emit_const_choice(9);
            emit.ops.last_mut().unwrap().const_alternatives =
                Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: 8 }]);
            reg
        } else {
            emit.emit_const_force(9)
        };
        let source = emit.emit_const_force(0);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
        let value = emit.emit_load(source);
        let store_scalar = |emit: &mut SsaEmitContext| {
            let sum = emit.emit_alu(Opcode::Add, literal, value);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, 1));
            emit.emit_store(scalar_out, sum);
        };
        if early_literal {
            store_scalar(&mut emit);
        }
        let ones = emit.emit_vbroadcast(scalar_out);
        let twos = emit.emit_valu(Opcode::Add, ones, ones);
        let threes = emit.emit_valu(Opcode::Add, ones, twos);
        let donor = emit.emit_valu(Opcode::Mul, threes, threes);
        let observed = if long_vector {
            let stage = emit.emit_fma(donor, threes, twos);
            emit.emit_valu(Opcode::Xor, stage, donor)
        } else {
            donor
        };
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8, VLEN as u32));
        emit.emit_vstore(vector_out, observed);
        if !early_literal {
            store_scalar(&mut emit);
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
    fn reuses_existing_arithmetic_and_checks_actual_literal_encodings() {
        let source = fixture(false, false, false);
        let (reused, report) = apply(clone_program(&source)).unwrap();
        assert_eq!(report.n_sites(), 1, "{report:?}");
        assert_eq!(source.ops.len(), reused.ops.len() + 1);
        assert_eq!(reused.vector_group_lanes.len(), 1);
        let mut before = [3u32; 16];
        let mut after = before;
        interp::run(&source, &mut before).unwrap();
        interp::run(&reused, &mut after).unwrap();
        assert_eq!(before, after);
        for (early, malformed) in [(true, false), (false, true)] {
            let guarded = fixture(early, malformed, false);
            let n = guarded.ops.len();
            let (unchanged, report) = apply(guarded).unwrap();
            assert_eq!(report.n_sites(), 0);
            assert_eq!(unchanged.ops.len(), n);
            assert_eq!(report.refused.is_some(), malformed);
        }
    }

    #[test]
    fn live_numeric_alternative_keeps_its_scalar_supplier() {
        let mut source = fixture(false, false, false);
        let scalar_out = source.ops[0].dest.unwrap();
        let id = source.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let reg = VReg::scalar(source.vreg_count);
        source.vreg_count += 1;
        let mut choice =
            crate::types::SsaOp::new(id, Engine::Load, Opcode::ConstChoice, Some(reg), vec![Operand::Imm(10)]);
        choice.produces_constant = Some(10);
        choice.const_alternatives = Some(vec![
            ConstEncoding::Load,
            ConstEncoding::AddImm { value: 10 },
            ConstEncoding::Add { a_value: 9, b_value: 1 },
        ]);
        source.ops.push(choice);
        source.vreg_def.insert(reg, id);
        let mut store = crate::types::SsaOp::new(
            id + 1,
            Engine::Store,
            Opcode::Store,
            None,
            vec![Operand::VReg(scalar_out), Operand::VReg(reg)],
        );
        store.mem_loc = Some(MemLocation::word(MemRegion::Values, 1));
        source.ops.push(store);
        let (_, report) = apply(source).unwrap();
        assert!(report.refused.is_none(), "{report:?}");
        assert_eq!(report.n_sites(), 0, "named arithmetic arm still needs the scalar");
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn matched_native_scalar_reuse_controls() {
        use crate::cpsat_scheduler::{CpsatObjective, CpsatStatus, CpsatTuning};
        use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;

        for long_vector in [false, true] {
            let original = fixture(false, false, long_vector);
            let (edited, report) = apply(clone_program(&original)).unwrap();
            assert_eq!(report.n_sites(), 1);
            let mut load_counts = Vec::new();
            for (name, program) in [("original", clone_program(&original)), ("resident", edited)] {
                let mut ctx = PipelineContext::new(program, PipelineConfig::default());
                ctx.config.compiler.enable_valu_shift = false;
                ctx.config.cpsat = Some(CpSatPipelineConfig {
                    deterministic_time_limit: Some(1.0),
                    verbose: false,
                    force_zero_gap: true,
                    tuning: CpsatTuning {
                        objective: CpsatObjective::Makespan,
                        workers: 1,
                        random_seed: Some(0),
                        ..Default::default()
                    },
                    ..Default::default()
                });
                ctx.run_cpsat_pipeline(true).unwrap();
                let tape = ctx.lowered_ops.as_ref().unwrap();
                for scalar in [0, 1, 42, u32::MAX] {
                    let mut expected = [0u32; 16];
                    expected[0] = scalar;
                    let mut actual = expected;
                    interp::run(&original, &mut expected).unwrap();
                    replay_lowered_fixture(tape, &mut actual);
                    assert_eq!(actual, expected);
                }
                let load = tape.iter().filter(|op| op.engine == Engine::Load).count();
                let proof = ctx.cpsat_extra.as_ref().unwrap();
                let (stats, status) = proof.solve.as_ref().unwrap();
                assert!(matches!(status, CpsatStatus::Optimal));
                assert_eq!(proof.lb_cycles, Some(ctx.final_metrics.cycles));
                eprintln!(
                    "resident literal long_vector={long_vector} {name} cycles={} LOAD={load} deterministic={}",
                    ctx.final_metrics.cycles, stats.deterministic_time
                );
                load_counts.push(load);
            }
            assert_eq!(load_counts[0], load_counts[1] + 1);
        }
    }
}
