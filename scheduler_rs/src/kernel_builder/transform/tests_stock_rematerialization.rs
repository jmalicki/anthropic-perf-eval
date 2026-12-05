//! Matched stock scheduling experiment; run explicitly under the solver slot.
use super::{interp, rematerialize::discover};
use crate::cpsat_scheduler::alt_groups::{apply_resolution, AltGroup};
use crate::cpsat_scheduler::{
    schedule_ssa_cpsat, ChoiceCountRow, CpsatObjective, CpsatTuning, SelectChoiceMode, SsaCpsatConfig, SsaCpsatHints,
    SymmetryRows,
};
use crate::kernel_builder::pipeline::passes::{
    AssignAddressesPass, ComputeBoundsPass, GreedySchedulePass, LowerToOpsPass,
};
use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
use crate::kernel_builder::{emit_ssa::compute_ssa_dependencies, KernelConfig, SsaTickTockKernelBuilder};
use crate::types::{ConstChoiceEncoding, Opcode, SelectChoiceEncoding, SlotVal};
use serde_json::json;
use std::collections::{BTreeMap, HashSet};

fn stock() -> PipelineContext {
    let mut program = SsaTickTockKernelBuilder::new(KernelConfig::new(4, 31, 16, 3)).build();
    compute_ssa_dependencies(&mut program.ops, &program.vreg_def, program.zero_vreg, Some(&program.vector_group_lanes));
    let mut ctx = PipelineContext::new(program, PipelineConfig::default());
    ctx.run_pass(&ComputeBoundsPass).unwrap();
    ctx.run_pass(&GreedySchedulePass).unwrap();
    ctx
}

fn samples() -> Vec<(Vec<u32>, Vec<u32>)> {
    let program = SsaTickTockKernelBuilder::new(KernelConfig::new(4, 31, 16, 3)).build();
    let mut result = Vec::new();
    for (header, seed) in [(7usize, 17u32), (8, u32::MAX - 2)] {
        let mut memory = vec![0u32; 200];
        memory[..7].copy_from_slice(&[3, 31, 16, 4, header as u32, header as u32 + 31, header as u32 + 47]);
        if header == 8 {
            memory[7] = header as u32 + 63;
        }
        for (i, v) in memory[header..header + 31].iter_mut().enumerate() {
            *v = seed.wrapping_add((i as u32).wrapping_mul(0x9e3779b9));
        }
        for (i, v) in memory[header + 47..header + 63].iter_mut().enumerate() {
            *v = seed.wrapping_add((i as u32).wrapping_mul(0x37ab));
        }
        let mut expected = memory.clone();
        interp::run(&program, &mut expected).unwrap();
        result.push((memory, expected));
    }
    result
}

#[test]
#[ignore = "four matched native stock scheduling arms; use the shared solver slot"]
fn stock_broadcast_retiming() {
    let original = stock();
    let peak = original.greedy_metrics.peak_live;
    let ordinary = original.cpsat_scratch_budget();
    let ids = |ctx: &PipelineContext| ctx.ops.iter().map(|o| (o.id, o.cycle)).collect::<Vec<_>>();
    let decisions = &original.greedy_decisions;
    assert!(decisions.shifted_ops.is_empty() && decisions.eliminated_vbroadcast_ops.is_empty());
    assert!(decisions.select_choice_encoding.values().all(|v| *v == SelectChoiceEncoding::Vselect));
    let mut by_encoding = BTreeMap::<String, Vec<String>>::new();
    for (id, enc) in &decisions.const_choice_encoding {
        let name = match enc {
            ConstChoiceEncoding::Load => "load",
            ConstChoiceEncoding::AddImm => "add_imm",
            _ => panic!("original ALU derivation cannot be pinned by this harness"),
        };
        by_encoding.entry(name.into()).or_default().push(id.to_string());
    }
    for list in by_encoding.values_mut() {
        list.sort();
    }
    assert_eq!(
        decisions.const_choice_encoding.len(),
        original.ops.iter().filter(|o| o.opcode == Opcode::ConstChoice).count()
    );
    assert_eq!(
        decisions.select_choice_encoding.len(),
        original.ops.iter().filter(|o| o.opcode == Opcode::SelectChoice).count()
    );
    let proposal = discover(&original.ops, &original.vector_group_lanes, original.vreg_count).unwrap();
    let selected = proposal.inline_ops[0];
    assert!(ordinary > peak && peak > 1);
    // Evaluate admission separately from the intentionally offered diagnostic.
    let admits = |budget, shifting| {
        let mut next = original.vreg_count;
        let mut offers = Vec::new();
        let cfg = SsaCpsatConfig { scratch_budget: budget, enable_valu_shift: shifting, ..Default::default() };
        super::rematerialize::offer(
            &original.ops,
            &original.vector_group_lanes,
            &mut next,
            &mut offers,
            &cfg,
            original.greedy_metrics.budget_exceeded || peak > budget,
        );
        !offers.is_empty()
    };
    let ordinary_admitted = admits(ordinary, original.config.compiler.enable_valu_shift);
    let tight_frozen_admitted = admits(peak - 1, false);
    assert!(!ordinary_admitted && tight_frozen_admitted);
    println!(
        "STOCK_CAL {}",
        json!({"ops":original.ops.len(),"greedy_cycles":original.greedy_metrics.cycles,"greedy_peak":peak,"ordinary":ordinary,
      "greedy_budget":original.greedy_metrics.budget,"stock_shifting_enabled":original.config.compiler.enable_valu_shift,
      "site":selected,"constants":by_encoding,"vselects":decisions.select_choice_encoding.len(),"ordinary_admitted":ordinary_admitted,"tight_frozen_admitted":tight_frozen_admitted})
    );
    let expected = samples();
    for budget in [ordinary, peak - 1] {
        for open in [false, true] {
            let mut ctx = stock();
            assert_eq!(ids(&ctx), ids(&original));
            assert_eq!(ctx.greedy_decisions.const_choice_encoding, decisions.const_choice_encoding);
            assert_eq!(ctx.greedy_decisions.select_choice_encoding, decisions.select_choice_encoding);
            let groups: &[AltGroup] = if open { std::slice::from_ref(&proposal) } else { &[] };
            let mut tuning = CpsatTuning {
                workers: 1,
                random_seed: Some(0),
                objective: CpsatObjective::Makespan,
                greedy_alap_slack: None,
                symmetry_rows: SymmetryRows::None,
                ..Default::default()
            };
            for (enc, sites) in &by_encoding {
                let want = sites.len() as i64;
                tuning.choice_restrictions.count_rows.push(ChoiceCountRow {
                    name: None,
                    sites: sites.clone(),
                    enc: enc.clone(),
                    lo: want,
                    hi: want,
                });
            }
            let greedy = ctx.ops.iter().map(|op| op.cycle).collect::<Vec<_>>();
            let immediates: HashSet<_> = decisions
                .const_choice_encoding
                .iter()
                .filter_map(|(i, e)| (*e == ConstChoiceEncoding::AddImm).then_some(*i))
                .collect();
            let cfg = SsaCpsatConfig {
                verbose: false,
                deterministic_time_limit: Some(1.0),
                force_zero_gap: true,
                scratch_budget: budget,
                enable_valu_shift: false,
                select_choice_mode: SelectChoiceMode::ForceVselect,
                tuning,
                ..Default::default()
            };
            crate::cpsat_scheduler::window::LAST_SOLVE.set(None);
            let result = schedule_ssa_cpsat(
                &ctx.ops,
                cfg,
                SsaCpsatHints {
                    greedy_hints: Some(&greedy),
                    const_add_imm_hints: Some(&immediates),
                    vector_group_lanes: Some(&ctx.vector_group_lanes),
                    zero_reserved: ctx.zero_vreg.is_some(),
                    alt_groups: (!groups.is_empty()).then_some(groups),
                    ..Default::default()
                },
                Some(peak <= budget),
            )
            .unwrap();
            let (stats, status) = crate::cpsat_scheduler::window::LAST_SOLVE.take().unwrap();
            let mut record = json!({"budget":budget,"open":open,"status":format!("{status:?}"),"deterministic_time":stats.deterministic_time,
                "num_variables":stats.num_variables,"num_constraints":stats.num_constraints,"stop":stats.stop});
            if let Some(mut result) = result {
                assert_eq!(result.const_choice_encoding, decisions.const_choice_encoding);
                assert_eq!(result.select_choice_encoding, decisions.select_choice_encoding);
                assert!(result.shifted_ops.is_empty() && result.eliminated_vbroadcast_ops.is_empty());
                for (op, &t) in ctx.ops.iter_mut().zip(&result.cycle_assignments) {
                    op.cycle = t;
                }
                let chosen = result.alt_resolution.as_ref().map_or(0, |r| r.chosen[0]);
                apply_resolution(
                    &mut ctx.ops,
                    &mut ctx.vreg_def,
                    groups,
                    Some(&ctx.vector_group_lanes),
                    &result.cycle_assignments,
                    result.alt_resolution.as_ref(),
                    &mut result.schedule_constraints,
                    &mut Vec::new(),
                )
                .unwrap();
                ctx.final_decisions = ctx.greedy_decisions.clone();
                ctx.final_metrics.cycles = result.makespan as usize;
                ctx.config.compiler.scratch_size = budget + usize::from(ctx.zero_vreg.is_some());
                ctx.compute_accounting();
                ctx.run_pass(&AssignAddressesPass).unwrap();
                let alloc = ctx.address_result.as_ref().unwrap();
                record["makespan"] = json!(result.makespan);
                record["bound"] = json!(result.lb_cycles);
                record["choice"] = json!(chosen);
                record["peak"] = json!(alloc.peak_live);
                record["words_used"] = json!(alloc.words_used);
                record["allocation_exceeded"] = json!(alloc.budget_exceeded);
                if !alloc.budget_exceeded {
                    assert!(crate::address_assign::verify_no_address_conflicts(
                        &alloc.live_intervals,
                        &alloc.vreg_to_addr
                    )
                    .is_empty());
                    ctx.run_pass(&LowerToOpsPass).unwrap();
                    let mut tape = vec![BTreeMap::<String, Vec<serde_json::Value>>::new(); result.makespan as usize];
                    for op in ctx.lowered_ops.as_ref().unwrap() {
                        if op.engine == crate::types::Engine::Barrier {
                            continue;
                        }
                        let slot = op
                            .slot
                            .iter()
                            .map(|s| match s {
                                SlotVal::Int(x) => json!(x),
                                SlotVal::Str(x) => json!(x),
                            })
                            .collect::<Vec<_>>();
                        let issue = tape[op.cycle as usize].entry(op.engine.as_str().into()).or_default();
                        issue.push(json!(slot));
                        assert!(
                            issue.len() <= op.engine.slot_limit(),
                            "cycle {} engine {:?} slot {:?} count {}",
                            op.cycle,
                            op.engine,
                            op.slot,
                            issue.len()
                        );
                    }
                    println!(
                        "STOCK_REPLAY {}",
                        json!({"budget":budget,"open":open,"tape":tape,"samples":expected,"scratch":ctx.config.compiler.scratch_size})
                    );
                }
            }
            println!("STOCK_RESULT {record}");
        }
    }
}
