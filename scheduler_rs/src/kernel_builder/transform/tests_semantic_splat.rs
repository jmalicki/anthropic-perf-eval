//! End-to-end reduced controls for native alternating splats.

use std::collections::HashMap;

use crate::address_assign::{assign_addresses, lower_ssa_ops, verify_no_address_conflicts, AddressAssignConfig};
use crate::cpsat_scheduler::alt_groups::apply_resolution;
use crate::cpsat_scheduler::{
    schedule_ssa_cpsat, CpsatObjective, CpsatStatus, CpsatTuning, SsaCpsatConfig, SsaCpsatHints,
};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
use crate::kernel_builder::{SsaEmitContext, SsaProgram};
use crate::types::{Engine, MachineConfig, MemLocation, MemRegion, Opcode, SsaOp, VLEN};

const CASES: usize = 6;
const TIGHT_SCRATCH_BUDGET: usize = 17;
const PRESSURE_CHAIN: i64 = 18;

fn fixture(pressure: Engine) -> PipelineContext {
    fixture_with(pressure, CASES, 1)
}

fn fixture_with(pressure: Engine, sites: usize, vector_chains: usize) -> PipelineContext {
    let mut e = SsaEmitContext::new();
    let seed = e.reserve_zero_vreg();
    // Keep the stock-width fixture VALU-bound instead of spending its
    // critical path reloading constant addresses.
    let mut streams = (vector_chains > 1)
        .then(|| (seed, e.emit_const_force(64), e.emit_const_force(1), e.emit_const_force(VLEN as i64)));
    for i in 0..sites {
        let (src_addr, dst_addr) = if let Some((src, dst, one, stride)) = &mut streams {
            let pair = (*src, *dst);
            if i + 1 < sites {
                *src = e.emit_alu(Opcode::Add, *src, *one);
                *dst = e.emit_alu(Opcode::Add, *dst, *stride);
            }
            pair
        } else {
            (e.emit_const_force(i as i64), e.emit_const_force((64 + i * VLEN) as i64))
        };
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, i as i64));
        let input = e.emit_load(src_addr);
        let value = e.emit_vbroadcast_force(input);
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, (64 + i * VLEN) as i64, VLEN as u32));
        e.emit_vstore(dst_addr, value);
    }
    let chain_output = (64 + sites * VLEN).max(128);
    if pressure == Engine::Flow {
        let chain_addr = e.emit_const_force(chain_output as i64);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
        let mut chain = e.emit_load(seed);
        for _ in 0..PRESSURE_CHAIN {
            chain = e.emit_add_imm(chain, 1);
        }
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 128));
        e.emit_store(chain_addr, chain);
    } else {
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        let load = e.emit_vload(seed);
        for chain in 0..vector_chains {
            let mut value = load;
            for _ in 0..PRESSURE_CHAIN {
                value = e.emit_valu(Opcode::Xor, value, value);
            }
            let address = chain_output + VLEN * chain;
            let chain_addr = e.emit_const_force(address as i64);
            e.set_next_mem_loc(MemLocation::block(MemRegion::Values, address as i64, VLEN as u32));
            e.emit_vstore(chain_addr, value);
        }
    }
    compute_ssa_dependencies(&mut e.ops, &e.vreg_def, e.zero_vreg, None);

    PipelineContext::new(
        SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            zero_vreg: e.zero_vreg,
            const_alternatives: e.const_alternatives,
            vector_group_lanes: e.vector_group_lanes,
        },
        PipelineConfig::default(),
    )
}

fn replay(ops: &[SsaOp], pressure: Engine, budget: usize, zero_vreg: Option<crate::types::VReg>) -> usize {
    let allocation = assign_addresses(
        ops,
        &AddressAssignConfig {
            budget,
            zero_vreg,
            fixed_vregs: zero_vreg.into_iter().map(|reg| (reg, 0)).collect(),
            scratch_pools: budget == TIGHT_SCRATCH_BUDGET,
            vreg_def: ops.iter().filter_map(|op| Some((op.dest?, op.id))).collect::<HashMap<_, _>>(),
            ..Default::default()
        },
    )
    .unwrap();
    assert!(!allocation.budget_exceeded);
    assert!(verify_no_address_conflicts(&allocation.live_intervals, &allocation.vreg_to_addr).is_empty());
    let lowered = lower_ssa_ops(ops, &allocation.vreg_to_addr).unwrap();
    for seed in [0u32, 1, 93, u32::MAX - 11] {
        let mut memory: Vec<_> = (0..160).map(|n: u32| seed.wrapping_add(n.wrapping_mul(0x9e3779b9))).collect();
        let mut expected = memory.clone();
        for i in 0..CASES {
            expected[64 + i * VLEN..64 + (i + 1) * VLEN].fill(memory[i]);
        }
        if pressure == Engine::Flow {
            expected[128] = memory[0].wrapping_add(PRESSURE_CHAIN as u32);
        } else {
            expected[128..136].fill(0);
        }
        super::tests_lowered_fixture::replay_lowered_fixture(&lowered, &mut memory);
        assert_eq!(memory, expected);
    }
    allocation.peak_live
}

fn solve(
    pressure: Engine,
    budget: usize,
    cap_scratch: bool,
    enable: bool,
    fixed: Option<&[usize]>,
) -> (usize, usize, usize) {
    let mut ctx = fixture(pressure);
    if enable {
        assert_eq!(super::semantic_splat::offer(&mut ctx, &[]).unwrap(), CASES);
    }
    let config = SsaCpsatConfig {
        deterministic_time_limit: Some(1.0),
        scratch_budget: if cap_scratch { budget - 1 } else { 0 },
        scratch_pools: budget == TIGHT_SCRATCH_BUDGET,
        force_zero_gap: true,
        enable_valu_shift: false,
        verbose: false,
        machine: MachineConfig { valu_slots: if pressure == Engine::Flow { 6 } else { 1 }, ..Default::default() },
        tuning: CpsatTuning {
            workers: 1,
            random_seed: Some(0),
            objective: CpsatObjective::Makespan,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut result = schedule_ssa_cpsat(
        &ctx.ops,
        config,
        SsaCpsatHints { alt_groups: enable.then_some(&ctx.alt_groups), fixed_alt_choices: fixed, ..Default::default() },
        None,
    )
    .unwrap()
    .unwrap();
    assert_eq!(result.status, CpsatStatus::Optimal);
    for (op, &cycle) in ctx.ops.iter_mut().zip(&result.cycle_assignments) {
        op.cycle = cycle;
    }
    apply_resolution(
        &mut ctx.ops,
        &mut ctx.vreg_def,
        &ctx.alt_groups,
        None,
        &result.cycle_assignments,
        result.alt_resolution.as_ref(),
        &mut result.schedule_constraints,
        &mut vec![],
    )
    .unwrap();
    let splats = ctx.ops.iter().filter(|op| op.opcode == Opcode::AlternatingSplat).count();
    let mask_ops =
        ctx.ops.iter().filter(|op| op.engine == Engine::Alu && matches!(op.opcode, Opcode::Eq | Opcode::Xor)).count();
    // The fixture already defines enough nonzero store addresses to fill the
    // even mask lanes. Only the four zero writers are paid.
    assert_eq!(mask_ops, if splats > 0 { VLEN / 2 } else { 0 });
    let peak = replay(&ctx.ops, pressure, budget, ctx.zero_vreg);
    (result.makespan, splats, peak)
}

#[test]
fn overlapping_carriers_win_when_valu_is_busy() {
    let ordinary = solve(Engine::Valu, 256, true, false, None);
    let carrier = solve(Engine::Valu, 256, true, true, Some(&[1; CASES]));
    let open = solve(Engine::Valu, 256, true, true, None);
    assert_eq!(ordinary.1, 0);
    assert_eq!(carrier.1, CASES);
    assert!(carrier.0 < ordinary.0);
    assert_eq!(open.0, carrier.0);
    assert_eq!(open.1, CASES);
    eprintln!("ordinary={ordinary:?}, forced={carrier:?}, open={open:?}");
}

#[test]
fn flow_pressure_keeps_the_original_broadcasts() {
    let ordinary = solve(Engine::Flow, 256, true, false, None);
    let carrier = solve(Engine::Flow, 256, true, true, Some(&[1; CASES]));
    let open = solve(Engine::Flow, 256, true, true, None);
    assert!(carrier.0 > ordinary.0);
    assert_eq!((open.0, open.1), (ordinary.0, ordinary.1));
    eprintln!("flow pressure ordinary={ordinary:?}, forced={carrier:?}, open={open:?}");
}

#[test]
fn scratch_pressure_keeps_the_original_broadcasts() {
    // At a select's read phase the carrier and mask already occupy 17 words,
    // before the reserved zero word or any other live destination is counted.
    let ordinary = solve(Engine::Valu, TIGHT_SCRATCH_BUDGET, true, false, None);
    let open = solve(Engine::Valu, TIGHT_SCRATCH_BUDGET, true, true, None);
    assert_eq!((open.0, open.1), (ordinary.0, 0));
    eprintln!("scratch pressure ordinary={ordinary:?}, open={open:?}");
}

#[test]
fn uncapped_model_still_lowers_valid_windows() {
    let open = solve(Engine::Valu, 256, false, true, None);
    assert_eq!(open.1, CASES);
}

#[test]
fn whole_kernel_pipeline_offers_and_lowers_splats() {
    use crate::kernel_builder::pipeline::CpSatPipelineConfig;
    let sites = 18;
    let mut ctx = fixture_with(Engine::Valu, sites, MachineConfig::default().valu_slots as usize);
    ctx.config.compiler.enable_valu_shift = false;
    ctx.config.scratch_budget = 256;
    ctx.config.cpsat = Some(CpSatPipelineConfig {
        deterministic_time_limit: Some(2.0),
        force_zero_gap: true,
        verbose: false,
        tuning: CpsatTuning {
            alternating_splat: true,
            workers: 1,
            random_seed: Some(0),
            objective: CpsatObjective::Makespan,
            ..Default::default()
        },
        ..Default::default()
    });
    ctx.run_cpsat_pipeline(true).unwrap();
    assert!(ctx.transform_sites.contains(&("alternating-splat".into(), sites)));
    let lowered = ctx.lowered_ops.unwrap();
    assert!(lowered.iter().any(|op| op.slot.first() == Some(&crate::types::SlotVal::Str("vselect".into()))));
    let mut memory = (0..280).map(|n: u32| n.wrapping_mul(u32::MAX - 16)).collect::<Vec<_>>();
    let values = memory[..sites].to_vec();
    super::tests_lowered_fixture::replay_lowered_fixture(&lowered, &mut memory);
    for (i, &value) in values.iter().enumerate() {
        assert_eq!(memory[64 + i * VLEN..64 + (i + 1) * VLEN], [value; VLEN]);
    }
}

#[test]
fn auxiliary_only_use_leaves_that_broadcast_inline() {
    let mut ctx = fixture(Engine::Valu);
    let output = ctx.ops.iter().find(|op| op.opcode == Opcode::Vbroadcast).unwrap().dest.unwrap();
    let store = ctx.ops.iter_mut().find(|op| op.opcode == Opcode::Vstore).unwrap();
    store.keep_live = Some(vec![output]);
    assert_eq!(super::semantic_splat::offer(&mut ctx, &[]).unwrap(), CASES - 1);
    assert!(ctx.alt_groups.iter().all(|group| !group.outputs.contains(&output)));
}

#[test]
fn nominal_nonzero_with_a_zero_encoding_cannot_supply_a_predicate_lane() {
    use crate::kernel_builder::alternating_splat::{windows, AlternatingSplat};
    use crate::types::{ConstEncoding, Operand};

    let mut ctx = fixture(Engine::Valu);
    assert_eq!(super::semantic_splat::offer(&mut ctx, &[]).unwrap(), CASES);
    let select = ctx.alt_groups[0].implementations[0]
        .ops
        .iter()
        .find(|op| op.opcode == Opcode::AlternatingSplat)
        .unwrap()
        .clone();
    let mask = AlternatingSplat::parse(&select).unwrap().mask;
    let def = ctx.ops.iter_mut().find(|op| op.dest == Some(mask[0])).unwrap();
    assert_eq!(def.opcode, Opcode::Const);
    def.opcode = Opcode::ConstChoice;
    def.srcs = vec![Operand::Imm(64)];
    def.produces_constant = Some(64);
    def.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::Sub { a_value: 1, b_value: 1 }]);
    ctx.ops.extend(ctx.alt_groups[0].implementations[0].ops.iter().cloned());
    assert!(windows(&ctx.ops).is_err());
}

#[test]
fn unrelated_issue_dependency_keeps_the_original_site() {
    let mut ctx = fixture(Engine::Valu);
    let first = ctx.ops.iter().find(|op| op.opcode == Opcode::Vbroadcast).unwrap().id;
    let reader = ctx.ops.iter_mut().rfind(|op| op.opcode == Opcode::Vstore).unwrap();
    reader.dep_ids.insert(first);
    assert_eq!(super::semantic_splat::offer(&mut ctx, &[]).unwrap(), CASES - 1);
    assert!(ctx.alt_groups.iter().all(|group| !group.inline_ops.contains(&first)));
}
