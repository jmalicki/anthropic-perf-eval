//! Hint passes: overwrite greedy_decisions (ConstChoice, SelectChoice, VALU shift) based on per-cycle slack.
//!
//! Run after GreedySchedulePass. Only modify `ctx.greedy_decisions`; do not change op.cycle.
//! When a hint pass is enabled, greedy runs with a fixed default so the pass "owns" the decision.

use std::collections::HashMap;

use crate::kernel_builder::pipeline::{Pass, PipelineContext, SchedulingDecisions};
use crate::kernel_builder::ssa_greedy::{is_two_op_select, justify::decided_engine};
use crate::types::{ConstChoiceEncoding, Engine, Opcode, SelectChoiceEncoding, SsaOp, VLEN};

/// Native issue slots in the input schedule, including the extra issue of a two-op select
/// and the scalar lanes of shifted vector operations.
#[derive(Default)]
struct IssueUsage(HashMap<(i32, Engine), usize>);

impl IssueUsage {
    fn from_schedule(ops: &[SsaOp], decisions: &SchedulingDecisions) -> Self {
        let mut usage = Self::default();
        for op in ops.iter().filter(|op| op.cycle >= 0) {
            if decisions.shifted_ops.contains(&op.id) {
                if let Some(lanes) = decisions.shifted_alu_cycles.get(&op.id) {
                    for &cycle in lanes {
                        *usage.slots(cycle, Engine::Alu) += 1;
                    }
                } else {
                    *usage.slots(op.cycle, Engine::Alu) += VLEN;
                }
                continue;
            }
            let engine = decided_engine(op, &decisions.const_choice_encoding, &decisions.select_choice_encoding);
            *usage.slots(op.cycle, engine) += 1;
            if engine == Engine::Valu && is_two_op_select(op) {
                *usage.slots(op.cycle + 1, Engine::Valu) += 1;
            }
        }
        usage
    }

    fn slots(&mut self, cycle: i32, engine: Engine) -> &mut usize {
        self.0.entry((cycle, engine)).or_default()
    }

    fn full(&self, cycle: i32, engine: Engine) -> bool {
        self.0.get(&(cycle, engine)).copied().unwrap_or_default() >= engine.slot_limit()
    }
}

/// ConstChoice hint pass: set AddImm where Flow has slack and Load is tight.
pub struct ConstChoiceHintPass;

impl Pass for ConstChoiceHintPass {
    fn name(&self) -> &'static str {
        "ConstChoiceHint"
    }

    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String> {
        let decisions = &mut ctx.greedy_decisions;
        let mut usage = IssueUsage::from_schedule(&ctx.ops, decisions);
        let mut flipped = 0;
        for op in ctx.ops.iter().filter(|op| op.opcode == Opcode::ConstChoice && op.cycle >= 0) {
            let cycle = op.cycle;
            if !usage.full(cycle, Engine::Flow)
                && usage.full(cycle, Engine::Load)
                && matches!(decisions.const_choice_encoding.get(&op.id), None | Some(ConstChoiceEncoding::Load))
            {
                decisions.const_choice_encoding.insert(op.id, ConstChoiceEncoding::AddImm);
                *usage.slots(cycle, Engine::Load) -= 1;
                *usage.slots(cycle, Engine::Flow) += 1;
                flipped += 1;
            }
        }
        Ok(format!("{} ConstChoice → AddImm", flipped))
    }
}

/// SelectChoice hint pass: free a saturated Flow slot with VALU work when all its issues fit.
pub struct SelectChoiceHintPass;

impl Pass for SelectChoiceHintPass {
    fn name(&self) -> &'static str {
        "SelectChoiceHint"
    }

    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String> {
        let decisions = &mut ctx.greedy_decisions;
        let mut usage = IssueUsage::from_schedule(&ctx.ops, decisions);
        let mut flipped = 0;
        for op in ctx.ops.iter().filter(|op| op.opcode == Opcode::SelectChoice && op.cycle >= 0) {
            let cycle = op.cycle;
            let needs_sub = is_two_op_select(op);
            // Native lowering requires either a precomputed delta or a subtract temporary.
            if op.delta_vreg.is_none() && !needs_sub {
                continue;
            }
            if matches!(decisions.select_choice_encoding.get(&op.id), Some(SelectChoiceEncoding::Fma))
                || !usage.full(cycle, Engine::Flow)
                || usage.full(cycle, Engine::Valu)
                || (needs_sub && usage.full(cycle + 1, Engine::Valu))
            {
                continue;
            }
            decisions.select_choice_encoding.insert(op.id, SelectChoiceEncoding::Fma);
            *usage.slots(cycle, Engine::Flow) -= 1;
            *usage.slots(cycle, Engine::Valu) += 1;
            if needs_sub {
                *usage.slots(cycle + 1, Engine::Valu) += 1;
            }
            flipped += 1;
        }
        Ok(format!("{} SelectChoice → FMA", flipped))
    }
}

/// VALU shift hint pass: add ops to shifted_ops where ALU has slack and VALU is tight.
pub struct ValuShiftHintPass;

impl Pass for ValuShiftHintPass {
    fn name(&self) -> &'static str {
        "ValuShiftHint"
    }

    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String> {
        use crate::kernel_builder::ssa_lower::can_ssa_valu_shift_to_alu;

        let decisions = &mut ctx.greedy_decisions;
        let mut usage = IssueUsage::from_schedule(&ctx.ops, decisions);
        let mut added = 0;
        for op in ctx.ops.iter().filter(|op| op.cycle >= 0 && can_ssa_valu_shift_to_alu(op)) {
            let cycle = op.cycle;
            if usage.full(cycle, Engine::Valu)
                && *usage.slots(cycle, Engine::Alu) + VLEN <= Engine::Alu.slot_limit()
                && decisions.shifted_ops.insert(op.id)
            {
                *usage.slots(cycle, Engine::Valu) -= 1;
                *usage.slots(cycle, Engine::Alu) += VLEN;
                added += 1;
            }
        }
        Ok(format!("{} VALU → ALU shift", added))
    }
}

// ============================================================================
// ScheduleWithFixedChoicesPass
// ============================================================================

/// Re-run greedy with encodings fixed from greedy_decisions (from hint passes or initial greedy).
///
/// Uses existing bounds; assigns new op.cycle to fill freed slots. Does not change greedy_decisions.
pub struct ScheduleWithFixedChoicesPass;

impl Pass for ScheduleWithFixedChoicesPass {
    fn name(&self) -> &'static str {
        "ScheduleWithFixedChoices"
    }

    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String> {
        use crate::kernel_builder::ssa_greedy;
        use crate::kernel_builder::ssa_greedy::GreedyBoundsUsage;

        let enable_valu_shift = ctx.config.compiler.enable_valu_shift;
        let strategy = ctx.config.compiler.pressure_policy();

        #[cfg(feature = "cpsat")]
        let is_cpsat_pipeline = ctx.config.cpsat.is_some();
        #[cfg(not(feature = "cpsat"))]
        let is_cpsat_pipeline = false;
        let use_full_bounds = (is_cpsat_pipeline && !ctx.config.compiler.cpsat_greedy_policy_bounds)
            || ctx.config.compiler.debug_ablations.greedy_use_full_bounds;

        let bounds_usage = match ctx.bounds.as_ref() {
            Some(b) if use_full_bounds => GreedyBoundsUsage::Full { asap: &b.asap, alap: &b.alap },
            Some(b) => GreedyBoundsUsage::PolicyOnly { asap: &b.asap, alap: &b.alap },
            None => GreedyBoundsUsage::None,
        };

        let vgl = if ctx.vector_group_lanes.is_empty() { None } else { Some(&ctx.vector_group_lanes) };
        let enable_capacity_deferral = ctx.config.bounds.enable_capacity_deferral;

        // Clone so we can pass refs while scheduler may read; scheduler must not overwrite greedy_decisions
        let fixed_const = ctx.greedy_decisions.const_choice_encoding.clone();
        let fixed_shifted = ctx.greedy_decisions.shifted_ops.clone();
        let fixed_select = ctx.greedy_decisions.select_choice_encoding.clone();
        let mut dummy_add_imm = std::collections::HashSet::new();
        let mut dummy_select_fma = std::collections::HashSet::new();
        let mut dummy_shifted = std::collections::HashSet::new();

        let mut diagnostics = ssa_greedy::GreedyDiagnostics::new(ctx.config.greedy_verbose);
        // Encodings are fixed here, so the scheduler makes no split shifts; the lane cycles
        // of the first greedy run no longer apply. Forced shifts need no extra handling: the
        // first greedy run recorded them in `shifted_ops`, which is the fixed encoding here.
        let shape = ctx.config.compiler.greedy_shape();
        let mut shifted_lane_cycles = std::collections::HashMap::new();
        let greedy_budget = ctx.greedy_budget();
        let (ssa_greedy::GreedyOutcome { cycles, budget_exceeded, peak_live }, _agreement) =
            ssa_greedy::schedule_ssa_greedy_shaped(
                &mut ctx.ops,
                ssa_greedy::GreedyRunConfig {
                    enable_valu_shift,
                    scratch_budget: greedy_budget,
                    bounds_usage: &bounds_usage,
                    strategy: &*strategy,
                    vector_group_lanes: vgl,
                    enable_capacity_deferral,
                },
                ssa_greedy::GreedyRecords {
                    shifted_ops: &mut dummy_shifted,
                    select_choice_fma_ops: Some(&mut dummy_select_fma),
                    select_sub_cycles: Some(&mut ctx.greedy_decisions.select_sub_cycles),
                    select_fma_cycles: Some(&mut ctx.greedy_decisions.select_fma_cycles),
                    const_add_imm_ops: Some(&mut dummy_add_imm),
                },
                // The three flags stay false: the encoding maps fix every choice.
                ssa_greedy::GreedyFixedChoices {
                    fixed_const_choice_encoding: Some(&fixed_const),
                    fixed_shifted_ops: Some(&fixed_shifted),
                    fixed_select_choice_encoding: Some(&fixed_select),
                    ..Default::default()
                },
                &mut diagnostics,
                &shape,
                &mut shifted_lane_cycles,
            )?;
        ctx.greedy_decisions.shifted_alu_cycles = shifted_lane_cycles;
        // A derivation the rerun could not honour was scheduled as a load: record what was
        // scheduled, so lowering never emits an ALU op the schedule did not place.
        let demoted = ssa_greedy::reconcile_const_choice_encodings(
            &mut ctx.greedy_decisions.const_choice_encoding,
            &diagnostics.const_alu_derive,
        );

        ctx.greedy_metrics = crate::kernel_builder::pipeline::SchedulingMetrics {
            cycles,
            peak_live,
            budget_exceeded,
            // The budget the scheduler ran against (headroom already subtracted).
            budget: greedy_budget,
            over_budget_cycles: diagnostics.over_budget_cycles,
        };

        Ok(format!("{} cycles (fixed choices; {} ALU-derived constants rescheduled as loads)", cycles, demoted))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::{emit_ssa::SsaEmitContext, pipeline::PipelineConfig, SsaProgram};
    use crate::types::{MemLocation, MemRegion, SlotVal, SsaOp, VReg, VLEN};

    #[test]
    fn test_select_hint_checks_every_valu_issue_cycle() {
        let cases = [
            (0, None, Some(VReg::vector(1)), SelectChoiceEncoding::Vselect),
            (1, None, Some(VReg::vector(1)), SelectChoiceEncoding::Vselect),
            (1, Some(VReg::vector(1)), None, SelectChoiceEncoding::Fma),
            (1, None, None, SelectChoiceEncoding::Vselect),
        ];
        for (full_cycle, delta, sub_temp, expected) in cases {
            let mut select = SsaOp::new(0, Engine::Flow, Opcode::SelectChoice, None, vec![]);
            select.cycle = 0;
            select.delta_vreg = delta;
            select.sub_temp_vreg = sub_temp;
            let ops = std::iter::once(select)
                .chain((1..=Engine::Valu.slot_limit()).map(|id| {
                    let mut op = SsaOp::new(id, Engine::Valu, Opcode::Add, None, vec![]);
                    op.cycle = full_cycle;
                    op
                }))
                .collect();
            let program = SsaProgram {
                ops,
                vreg_def: Default::default(),
                vreg_count: 2,
                const_alternatives: vec![],
                zero_vreg: None,
                vector_group_lanes: Default::default(),
            };
            let mut ctx = PipelineContext::new(program, PipelineConfig::default());
            ctx.greedy_decisions.select_choice_encoding.insert(0, SelectChoiceEncoding::Vselect);
            SelectChoiceHintPass.run(&mut ctx).unwrap();
            assert_eq!(ctx.greedy_decisions.select_choice_encoding[&0], expected);
        }
    }

    #[test]
    fn test_select_hint_moves_flow_selects_to_valu() {
        let mut emit = SsaEmitContext::new();
        let one = emit.emit_const(1);
        let five = emit.emit_const(5);
        let three = emit.emit_const(3);
        let condition = emit.emit_vbroadcast(one);
        let true_val = emit.emit_vbroadcast(five);
        let false_val = emit.emit_vbroadcast(three);
        let select = emit.emit_select_choice(condition, true_val, false_val);
        let select_id = emit.ops.last().unwrap().id;
        let address = emit.emit_const(100);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        emit.emit_vstore(address, select);

        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let mut config = PipelineConfig::default();
        config.compiler.enable_select_choice_hint_pass = true;
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_greedy_pipeline(true).unwrap();

        let ops = ctx.lowered_ops.unwrap();
        let mut select_ops: Vec<_> = ops.iter().filter(|op| op.from_select_choice == Some(select_id)).collect();
        select_ops.sort_by_key(|op| op.cycle);
        assert_eq!(select_ops.len(), 2);
        assert!(select_ops.iter().all(|op| op.engine == Engine::Valu));
        assert_eq!(select_ops[0].slot[0], SlotVal::Str("-".into()));
        assert_eq!(select_ops[1].slot[0], SlotVal::Str("multiply_add".into()));
        assert_eq!(select_ops[1].cycle, select_ops[0].cycle + 1);
        let store = ops.iter().find(|op| op.engine == Engine::Store).unwrap();
        assert!(store.cycle > select_ops[1].cycle);
    }
}
