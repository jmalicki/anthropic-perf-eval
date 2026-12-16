//! CP-SAT scheduling pass.
//!
//! Runs the full-kernel CP-SAT solver to find an optimal schedule,
//! using greedy decisions as warm-start hints.

use super::tag_alt_groups;
use std::collections::HashSet;

use crate::cpsat_scheduler::{build_cse_groups, schedule_ssa_cpsat, SsaCpsatHints};
use crate::kernel_builder::pipeline::context::SchedulingDecisions;
use crate::kernel_builder::pipeline::{CpSatExtra, Pass, PipelineContext, SchedulingMetrics};
use crate::types::Opcode;

/// Runs the CP-SAT solver on the full kernel.
///
/// Reads greedy decisions from `ctx.greedy_decisions` as hints, runs the
/// CP-SAT solver, and populates `ctx.final_decisions` and `ctx.final_metrics`.
pub struct CpSatSchedulePass;

impl Pass for CpSatSchedulePass {
    fn name(&self) -> &'static str {
        "CpSatSchedule"
    }

    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String> {
        let cpsat_pipeline_config =
            ctx.config.cpsat.as_ref().ok_or_else(|| "CpSatSchedulePass requires cpsat config".to_string())?;

        let enable_valu_shift = ctx.config.compiler.enable_valu_shift;
        // A cut sub-program's live-ins at declared addresses hold those words throughout, as
        // address assignment reserves them (`fixed_vregs`): they come off the budget instead of
        // entering the scratch model. (0 = no scratch constraint stays 0.)
        let scratch_budget = match (&ctx.subprogram, ctx.cpsat_scratch_budget()) {
            (Some(boundary), budget) if budget > 0 => {
                budget.checked_sub(boundary.fixed_words()).filter(|&b| b > 0).ok_or_else(|| {
                    format!(
                        "sub-program: live-ins at fixed addresses take {} words, the scratch budget is {}",
                        boundary.fixed_words(),
                        budget
                    )
                })?
            }
            (_, budget) => budget,
        };
        let segment =
            ctx.subprogram.as_ref().map(|boundary| boundary.segment_inputs(&ctx.ops, &ctx.vector_group_lanes));

        let live_in_ready = ctx
            .subprogram
            .as_ref()
            .map(|boundary| boundary.live_ins.iter().map(|(&value, info)| (value, info.ready)).collect());

        // Build CP-SAT config
        let mut cpsat_config = cpsat_pipeline_config.to_full_kernel_config(scratch_budget);
        cpsat_config.enable_valu_shift = enable_valu_shift;
        cpsat_config.scratch_pools = ctx.config.compiler.scratch_model.is_pools();

        // Collect hints from greedy decisions
        let greedy_hints: Vec<i32> = ctx.ops.iter().map(|op| op.cycle).collect();

        // Build shift hints (from greedy)
        let shift_hints_set = if enable_valu_shift && !ctx.greedy_decisions.shifted_ops.is_empty() {
            Some(ctx.greedy_decisions.shifted_ops.clone())
        } else {
            None
        };
        let shift_hints = shift_hints_set.as_ref();

        // Build SelectChoice hints (Fma op ids from greedy)
        let op_ids: HashSet<usize> = ctx.ops.iter().map(|op| op.id).collect();
        let select_hints_set: HashSet<usize> = ctx
            .greedy_decisions
            .select_choice_encoding
            .iter()
            .filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma))
            .map(|(id, _)| *id)
            .filter(|id| op_ids.contains(id))
            .collect();
        let select_hints = if select_hints_set.is_empty() { None } else { Some(&select_hints_set) };

        let greedy_budget_exceeded =
            ctx.greedy_metrics.budget_exceeded || (scratch_budget > 0 && ctx.greedy_metrics.peak_live > scratch_budget);

        // Reset cycles before CP-SAT
        for op in &mut ctx.ops {
            op.cycle = -1;
        }

        let enable_cse = cpsat_pipeline_config.enable_cse_groups;
        let mut cse_groups = if enable_cse { build_cse_groups(&ctx.ops) } else { vec![] };
        if ctx.subprogram.is_none() && ctx.ops.iter().any(|op| op.parallel_mux_choice) {
            let reserved = cse_groups.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0);
            crate::kernel_builder::transform::collected_field_select::offer_groups(ctx, reserved);
        }
        if cpsat_config.tuning.gather_pack_choice && !cpsat_config.scratch_pools && ctx.subprogram.is_none() {
            let first_vreg = cse_groups.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0);
            let count = ctx.offer_gather_pack_choices(first_vreg)?;
            ctx.transform_sites.push(("gather-pack-choice".into(), count));
        }
        let const_add_imm_hints: std::collections::HashSet<usize> = ctx
            .greedy_decisions
            .const_choice_encoding
            .iter()
            .filter(|(_, e)| matches!(e, crate::types::ConstChoiceEncoding::AddImm))
            .map(|(id, _)| *id)
            .collect();
        let tag = tag_alt_groups::enabled(ctx);
        let tags = if tag {
            Some(tag_alt_groups::offer(ctx, &cse_groups, shift_hints, Some(&const_add_imm_hints))?)
        } else {
            None
        };
        if ctx.subprogram.is_none() && cse_groups.is_empty() {
            crate::kernel_builder::transform::rematerialize::offer(
                &ctx.ops,
                &ctx.vector_group_lanes,
                &mut ctx.vreg_count,
                &mut ctx.alt_groups,
                &cpsat_config,
                greedy_budget_exceeded,
            );
        }
        if !tag && cpsat_config.tuning.loaded_address_field_choice && ctx.subprogram.is_none() {
            let count = crate::kernel_builder::transform::loaded_address_field::offer_loaded_address_field(ctx)?;
            ctx.transform_sites.push(("loaded-address-field-choice".into(), count));
        }
        if let Some(ordinal) = cpsat_config.tuning.packed_xor_choice {
            if ctx.subprogram.is_none() {
                crate::kernel_builder::transform::packed_xor_choice::offer(
                    ctx,
                    ordinal,
                    &mut cse_groups,
                    cpsat_config.select_choice_mode,
                )?;
                ctx.transform_sites.push(("packed-xor-choice".into(), 1));
            }
        }
        if let Some(ordinal) = cpsat_config.tuning.packet_payload_choice {
            if ctx.subprogram.is_none() {
                let first_vreg = cse_groups.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0);
                crate::kernel_builder::transform::packet_payload_choice::offer(ctx, ordinal, first_vreg)?;
                ctx.transform_sites.push(("packet-payload-choice".into(), 1));
            }
        }
        if !tag && cpsat_config.tuning.unit_fma_choice && ctx.subprogram.is_none() {
            let first_vreg = cse_groups.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0);
            let count = crate::kernel_builder::transform::unit_fma::offer_unit_fma(ctx, first_vreg)?;
            ctx.transform_sites.push(("unit-fma-choice".into(), count));
        }
        if cpsat_config.tuning.carrier_rebias && ctx.subprogram.is_none() {
            let count = crate::kernel_builder::transform::carrier_rebias::offer(ctx, &cse_groups, shift_hints)?;
            ctx.transform_sites.push(("carrier-rebias".into(), count));
        }
        if cpsat_config.tuning.supplied_affine_select && ctx.subprogram.is_none() {
            let count = crate::kernel_builder::transform::supplied_affine_select::offer(ctx, &cse_groups, shift_hints)?;
            ctx.transform_sites.push(("supplied-affine-select".into(), count));
        }
        if cpsat_config.tuning.cursor_mask_choice && ctx.subprogram.is_none() {
            let count = crate::kernel_builder::transform::supplied_affine_select::offer_cursor_masks(
                ctx,
                &cse_groups,
                shift_hints,
            )?;
            ctx.transform_sites.push(("cursor-mask-choice".into(), count));
        }
        if cpsat_config.tuning.compact_child_staging && ctx.subprogram.is_none() && cse_groups.is_empty() {
            let count = crate::kernel_builder::transform::child_staging::offer(ctx);
            ctx.transform_sites.push(("compact-child-staging-choice".into(), count));
        }
        if cpsat_config.tuning.resident_scalar_const
            && ctx.subprogram.is_none()
            && cse_groups.is_empty()
            && cpsat_config.const_choice_mode == crate::cpsat_scheduler::ConstChoiceMode::Optimize
        {
            let count = crate::kernel_builder::transform::resident_scalar_const::offer(ctx, &greedy_hints)?;
            ctx.transform_sites.push(("resident-scalar-const".into(), count));
        }
        if cpsat_config.tuning.alternating_splat && ctx.subprogram.is_none() {
            let count = crate::kernel_builder::transform::semantic_splat::offer(ctx, &cse_groups)?;
            ctx.transform_sites.push(("alternating-splat".into(), count));
        }
        if cpsat_config.tuning.affine_displacement_choice && ctx.subprogram.is_none() {
            let count = if cse_groups.is_empty() {
                crate::kernel_builder::transform::affine_displacement::offer(ctx, 0)?
            } else {
                0
            };
            ctx.transform_sites.push(("affine-displacement-choice".into(), count));
        }
        let cpsat_pipeline_config = ctx.config.cpsat.as_ref().expect("CP-SAT config");
        let forced_shifts = cpsat_pipeline_config.forced_shifts.as_ref();
        let cse_groups_ref = if cse_groups.is_empty() { None } else { Some(cse_groups.as_slice()) };
        // A cut with a fixed reference (`SubprogramSpec::fixed`): the window probe's all-fixed
        // check, every op and encoding pinned to it, hinted with it, nothing to search.
        let fixed_window = ctx.subprogram.as_ref().and_then(|b| b.fixed.as_ref()).map(|reference| {
            crate::cpsat_scheduler::window::CpsatWindow {
                start: 0,
                len: 0,
                fix_window_encodings: true,
                reference: reference.clone(),
                prune: false,
            }
        });
        let (fixed_cycles, fixed_add_imm) = match &fixed_window {
            Some(w) => {
                cpsat_config.tuning.workers = 1;
                let add_imm: HashSet<usize> = w
                    .reference
                    .const_choice_encoding
                    .iter()
                    .filter(|(_, e)| matches!(e, crate::types::ConstChoiceEncoding::AddImm))
                    .map(|(&id, _)| id)
                    .collect();
                (w.hint_cycles(), add_imm)
            }
            None => (Vec::new(), HashSet::new()),
        };
        let reference = fixed_window.as_ref().map(|w| &w.reference);
        if ctx.subprogram.is_some() {
            crate::cpsat_scheduler::window::LAST_SOLVE.set(None);
        }
        let mut cpsat_result = schedule_ssa_cpsat(
            &ctx.ops,
            cpsat_config,
            SsaCpsatHints {
                greedy_hints: Some(if reference.is_some() { &fixed_cycles } else { &greedy_hints }),
                shift_hints: reference.map(|r| &r.shifted_ops).or(shift_hints),
                shifted_lane_cycle_hints: Some(&ctx.greedy_decisions.shifted_alu_cycles)
                    .filter(|lanes| !lanes.is_empty() && reference.is_none()),
                alu_lane_hints: reference.map(|r| &r.shifted_alu_cycles),
                window: fixed_window.as_ref(),
                forced_shifts,
                select_choice_hints: reference.map(|r| &r.select_fma_ops).or(select_hints),
                const_add_imm_hints: Some(if reference.is_some() { &fixed_add_imm } else { &const_add_imm_hints }),
                eliminate_vbroadcast_hints: None,
                initial_live: segment.as_ref().map(|(initial_live, _)| initial_live.as_slice()),
                live_in_ready: live_in_ready.as_ref(),
                issue_calendar: ctx.subprogram.as_ref().and_then(|b| b.issue_calendar.as_ref()),
                live_out_vregs: segment.as_ref().map(|(_, live_out)| live_out).filter(|s| !s.is_empty()),
                live_through_vregs: None,
                cse_groups: cse_groups_ref,
                vector_group_lanes: Some(&ctx.vector_group_lanes),
                zero_reserved: ctx.zero_vreg.is_some(),
                alt_groups: (!ctx.alt_groups.is_empty()).then_some(ctx.alt_groups.as_slice()),
                ..Default::default()
            },
            // `Some(false)` makes the model drop the hint's dates as bounds, so it is passed
            // only for a greedy hint known to be over budget. The greedy counts neither a cut's
            // live-ins nor its live-outs past their last read: a cut's schedule it reports within
            // budget is not known to fit (`None`), one it reports over budget is over. A fixed
            // reference is not the greedy's schedule; its scratch is not known here either.
            match (reference.is_some(), greedy_budget_exceeded, ctx.subprogram.is_some()) {
                (true, _, _) | (false, false, true) => None,
                (false, true, _) => Some(false),
                (false, false, false) => Some(true),
            },
        )
        .and_then(|o| {
            o.ok_or_else(|| {
                if ctx.subprogram.is_some() {
                    if let Some((stats, status)) = crate::cpsat_scheduler::window::LAST_SOLVE.take() {
                        return subprogram_failure(fixed_window.is_some(), &stats, status);
                    }
                }
                "CP-SAT scheduling failed".to_string()
            })
        })?;

        if let Some(tags) = tags {
            tags.record(ctx, &cpsat_result)?;
        }
        // Apply cycle assignments
        for (idx, op) in ctx.ops.iter_mut().enumerate() {
            if idx < cpsat_result.cycle_assignments.len() {
                op.cycle = cpsat_result.cycle_assignments[idx];
            }
        }
        // Resolve the choice families against the same expanded operation list.
        crate::cpsat_scheduler::vector_const_choice::apply_solver_result(
            &mut ctx.ops,
            &mut ctx.vreg_def,
            &ctx.alt_groups,
            &ctx.vector_group_lanes,
            ctx.zero_vreg,
            &mut cse_groups,
            &mut cpsat_result,
        )?;
        // The offers describe pre-resolution operation IDs. A later pass
        // must discover its alternatives against the resolved SSA.
        if cpsat_result.alt_resolution.is_some() {
            ctx.discard_unused_gather_pack_inputs();
            ctx.alt_groups.clear();
        }

        let cycles = cpsat_result.makespan;

        // Populate final decisions from CP-SAT result
        ctx.final_decisions = SchedulingDecisions {
            shifted_ops: cpsat_result.shifted_ops,
            select_choice_encoding: cpsat_result.select_choice_encoding,
            const_choice_encoding: cpsat_result.const_choice_encoding,
            shifted_alu_cycles: cpsat_result.shifted_alu_cycles.clone(),
            eliminated_vbroadcast_ops: cpsat_result.eliminated_vbroadcast_ops.clone(),
            eliminated_vb_to_scalar_producer: cpsat_result.eliminated_vb_to_scalar_producer.clone(),
            select_sub_cycles: Default::default(),
            select_fma_cycles: Default::default(),
            cse_groups,
            cse_group_results: cpsat_result.cse_group_results.clone(),
            ..Default::default()
        };

        ctx.final_metrics = SchedulingMetrics {
            cycles,
            peak_live: 0, // Will be set by address assignment
            budget_exceeded: false,
            ..Default::default()
        };

        // Capture CP-SAT-specific extra results
        // Reindex cycles when a choice changed the program's operation list.
        let ssa_cycle_assignments: Vec<i32> =
            if cpsat_result.alt_resolution.is_some() || !cpsat_result.vector_const_resolution.absent_roots.is_empty() {
                ctx.ops.iter().map(|op| op.cycle).collect()
            } else {
                cpsat_result.cycle_assignments.clone()
            };
        let ssa_ops_bulk_move: Vec<(usize, Vec<usize>)> = ctx
            .ops
            .iter()
            .map(|o| {
                let on_fma = ctx.final_decisions.select_choice_encoding.get(&o.id)
                    == Some(&crate::types::SelectChoiceEncoding::Fma);
                (o.id, o.deps_of_chosen_form(on_fma).collect())
            })
            .collect();

        ctx.cpsat_extra = Some(CpSatExtra {
            empty_cycle_count: cpsat_result.empty_cycle_count,
            makespan_driven_by_capacity: cpsat_result.makespan_driven_by_capacity,
            schedule_constraints: cpsat_result.schedule_constraints.clone(),
            ssa_cycle_assignments,
            ssa_ops_bulk_move,
            lb_cycles: cpsat_result.lb_cycles,
            lb_scope: cpsat_result.lb_cycles.map(|_| cpsat_result.lb_scope),
            cpsat_scratch_budget: Some(scratch_budget),
            solve: cpsat_result.solve_stats.clone().map(|stats| (stats, cpsat_result.status)),
        });

        // Report choices
        let const_total = ctx.ops.iter().filter(|o| o.opcode == Opcode::ConstChoice).count();
        let const_add_imm = ctx
            .final_decisions
            .const_choice_encoding
            .values()
            .filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm))
            .count();
        let select_total = ctx.ops.iter().filter(|o| o.opcode == Opcode::SelectChoice).count();
        let select_fma = ctx
            .final_decisions
            .select_choice_encoding
            .values()
            .filter(|e| matches!(e, crate::types::SelectChoiceEncoding::Fma))
            .count();

        Ok(format!(
            "{} cycles (greedy was {}), {} VALU shifted | ConstChoice: {} AddImm, {} Load | SelectChoice: {} FMA, {} vselect",
            cycles,
            ctx.greedy_metrics.cycles,
            ctx.final_decisions.shifted_ops.len(),
            const_add_imm,
            const_total.saturating_sub(const_add_imm),
            select_fma,
            select_total.saturating_sub(select_fma),
        ))
    }
}

fn subprogram_failure(
    fixed: bool,
    stats: &crate::cpsat_scheduler::window::WindowSolveStats,
    status: crate::cpsat_scheduler::CpsatStatus,
) -> String {
    use crate::cpsat_scheduler::CpsatStatus;

    let outcome = match (fixed, status) {
        (true, CpsatStatus::Infeasible) => "fixed reference: infeasible in this CP-SAT model",
        (true, CpsatStatus::Unknown) => "fixed reference: validation incomplete",
        (false, CpsatStatus::Unknown) => "subprogram: search incomplete",
        _ => "subprogram: CP-SAT scheduling failed",
    };
    format!("{outcome} ({status:?}, {}, {} deterministic time consumed)", stats.stop, stats.deterministic_time)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::{window::WindowSolveStats, CpsatStatus};

    #[test]
    fn fixed_reference_timeout_is_incomplete() {
        let mut stats = WindowSolveStats {
            num_variables: 0,
            num_constraints: 0,
            wall_secs: 1.0,
            deterministic_time: 0.125,
            stop: "wall-clock backstop".into(),
            issue_hint: None,
        };
        let timeout = subprogram_failure(true, &stats, CpsatStatus::Unknown);
        assert!(
            timeout.contains("validation incomplete (Unknown, wall-clock backstop, 0.125 deterministic time consumed)")
        );
        assert!(!timeout.contains("infeasible"));
        stats.stop = "proved".into();
        assert!(subprogram_failure(true, &stats, CpsatStatus::Infeasible).contains("infeasible"));
    }
}
