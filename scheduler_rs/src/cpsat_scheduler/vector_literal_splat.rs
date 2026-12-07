//! One LOAD or FLOW instruction per lane of a compiler-proved constant vector.
use cp_sat::builder::{BoolVar, CpModelBuilder, IntVar, IntervalVar, LinearExpr};
use cp_sat::proto::CpSolverResponse;

use super::op_times::OpTimes;
use crate::types::{Engine, VectorLiteralSplat, VLEN};

struct Lane {
    cycle: IntVar,
    flow: Option<BoolVar>,
}

pub(crate) struct SplatVars {
    pub(crate) selected: BoolVar,
    pub(crate) broadcast: BoolVar,
    pub(crate) valu: BoolVar,
    pub(crate) first_write: IntVar,
    pub(crate) loads: Vec<IntervalVar>,
    pub(crate) flows: Vec<IntervalVar>,
    lanes: Vec<Lane>,
    literal: i64,
}

impl SplatVars {
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn create(
        model: &mut CpModelBuilder,
        idx: usize,
        literal: i64,
        alternative: BoolVar,
        splat_only: bool,
        presence: Option<BoolVar>,
        hinted: bool,
        times: &OpTimes,
        horizon: i64,
        zero_reserved: bool,
    ) -> Self {
        let selected = model.new_bool_var_with_name(format!("vc_splat_{idx}"));
        let broadcast = model.new_bool_var_with_name(format!("vc_broadcast_{idx}"));
        let valu = model.new_bool_var_with_name(format!("vc_valu_{idx}"));
        model.add_eq(LinearExpr::from(broadcast) + alternative, valu);
        model.add_eq(LinearExpr::from(valu) + selected, presence.map_or_else(|| LinearExpr::from(1), LinearExpr::from));
        if splat_only {
            model.add_eq(alternative, 0);
        }
        model.add_hint(selected, 0);
        model.add_hint(broadcast, i64::from(hinted));
        model.add_hint(valu, i64::from(hinted));

        let mut lanes: Vec<Lane> = Vec::with_capacity(VLEN);
        let mut loads = Vec::with_capacity(VLEN);
        let mut flows = Vec::with_capacity(VLEN);
        for lane in 0..VLEN {
            let cycle = model.new_int_var_with_name([(0, horizon - 1)], format!("vc_splat_cycle_{idx}_{lane}"));
            let flow = if zero_reserved {
                let load = model.new_bool_var_with_name(format!("vc_splat_load_{idx}_{lane}"));
                let flow = model.new_bool_var_with_name(format!("vc_splat_flow_{idx}_{lane}"));
                model.add_eq(LinearExpr::from(load) + flow, selected);
                model.add_hint(load, 0);
                model.add_hint(flow, 0);
                loads.push(model.new_optional_fixed_size_interval_var(cycle, 1, load));
                flows.push(model.new_optional_fixed_size_interval_var(cycle, 1, flow));
                Some(flow)
            } else {
                loads.push(model.new_optional_fixed_size_interval_var(cycle, 1, selected));
                None
            };
            // Every lane is the same word, and nothing can read any lane until
            // the entire vector is ready. Its physical lane order can be sorted.
            if let Some(previous) = lanes.last() {
                model.add_ge(cycle, previous.cycle);
            }
            let ready = model.add_ge(times.issue(), cycle);
            model.only_enforce_if(ready, [selected]);
            model.set_constraint_name(ready, &format!("vc_splat_ready_{idx}_{lane}"));
            let inactive = model.add_eq(cycle, 0);
            model.only_enforce_if(inactive, [!selected]);
            model.add_hint(cycle, 0);
            lanes.push(Lane { cycle, flow });
        }
        let first_write = model.new_int_var_with_name([(0, horizon - 1)], format!("vc_first_write_{idx}"));
        let splat_start = model.add_eq(first_write, lanes[0].cycle);
        model.only_enforce_if(splat_start, [selected]);
        let valu_start = model.add_eq(first_write, times.issue());
        model.only_enforce_if(valu_start, [!selected]);
        let finish = model.add_eq(times.issue(), lanes[VLEN - 1].cycle);
        model.only_enforce_if(finish, [selected]);
        Self { selected, broadcast, valu, first_write, loads, flows, lanes, literal }
    }

    pub(crate) fn extract(&self, response: &CpSolverResponse) -> Option<VectorLiteralSplat> {
        self.selected.solution_value(response).then(|| VectorLiteralSplat {
            value: self.literal,
            lanes: self
                .lanes
                .iter()
                .map(|lane| {
                    let engine = if lane.flow.is_some_and(|flow| flow.solution_value(response)) {
                        Engine::Flow
                    } else {
                        Engine::Load
                    };
                    (engine, lane.cycle.solution_value(response) as i32)
                })
                .collect(),
        })
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
    use crate::kernel_builder::pipeline::passes::{
        AssignAddressesPass, ComputeBoundsPass, CpSatSchedulePass, GreedySchedulePass, LowerToOpsPass,
    };
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
    use crate::kernel_builder::ssa_program::SsaProgram;
    use crate::types::{Engine, MemLocation, MemRegion, Opcode, SlotVal, VLEN};

    #[test]
    fn literal_splat_uses_both_engines_and_replays_after_address_allocation() {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let seed = emit.emit_const_choice(1);
        let first = emit.emit_alu(Opcode::Add, seed, seed);
        let second = emit.emit_alu(Opcode::Add, first, first);
        let literal = emit.emit_const_choice(42);
        let vector = emit.emit_vbroadcast(literal);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        emit.emit_vstore(zero, vector);
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, None);
        // Give the broadcast root an ordering edge to represent a delayed
        // scalar materialization. The independently proven literal can bypass it.
        let delay = emit.ops[emit.vreg_def[&second]].id;
        emit.ops[emit.vreg_def[&literal]].dep_ids.insert(delay);
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        for (enable, expected) in [(false, 6), (true, 4)] {
            let mut cp =
                CpSatPipelineConfig { deterministic_time_limit: Some(1.0), force_zero_gap: true, ..Default::default() };
            cp.tuning.workers = 1;
            cp.tuning.vector_literal_splats = enable;
            let mut ctx = PipelineContext::new(
                SsaProgram {
                    ops: program.ops.clone(),
                    vreg_def: program.vreg_def.clone(),
                    vreg_count: program.vreg_count,
                    const_alternatives: program.const_alternatives.clone(),
                    zero_vreg: program.zero_vreg,
                    vector_group_lanes: program.vector_group_lanes.clone(),
                },
                PipelineConfig { cpsat: Some(cp), verbose: false, ..Default::default() },
            );
            ctx.run_pass(&ComputeBoundsPass).unwrap();
            ctx.run_pass(&GreedySchedulePass).unwrap();
            ctx.run_pass(&CpSatSchedulePass).unwrap();
            assert_eq!(ctx.final_metrics.cycles, expected);
            assert_eq!(ctx.cpsat_extra.as_ref().unwrap().lb_cycles, Some(expected));
            if !enable {
                continue;
            }
            let splat_op = ctx.ops.iter().find(|op| op.dest == Some(vector)).unwrap();
            let splat = splat_op.vector_literal_splat.as_ref().unwrap();
            assert_eq!(splat.lanes.len(), VLEN);
            for engine in [Engine::Load, Engine::Flow] {
                assert!(splat.lanes.iter().any(|&(e, _)| e == engine));
            }
            assert_eq!(splat.lanes.iter().map(|&(_, cycle)| cycle).max(), Some(2));
            let root = ctx.ops.iter().find(|op| op.dest == Some(literal)).expect("ordered scalar must remain");
            assert!(root.dep_ids.contains(&delay));
            ctx.run_pass(&AssignAddressesPass).unwrap();
            ctx.run_pass(&LowerToOpsPass).unwrap();
            let mut bundles = vec![BTreeMap::<&str, Vec<Vec<serde_json::Value>>>::new(); expected];
            for op in ctx.lowered_ops.unwrap() {
                bundles[op.cycle as usize].entry(op.engine.as_str()).or_default().push(
                    op.slot
                        .iter()
                        .map(|value| match value {
                            SlotVal::Str(value) => serde_json::json!(value),
                            SlotVal::Int(value) => serde_json::json!(value),
                        })
                        .collect(),
                );
            }
            assert_eq!(bundles[3]["store"][0][0], "vstore");
            if let Some(path) = std::env::var_os("APE_TEST_SPLAT_BUNDLES") {
                std::fs::write(path, serde_json::to_vec(&bundles).unwrap()).unwrap();
            }
        }
    }
}
