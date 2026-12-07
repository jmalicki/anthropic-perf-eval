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

fn replay(
    ops: &[SsaOp],
    pressure: Engine,
    budget: usize,
    zero_vreg: Option<crate::types::VReg>,
    sites: usize,
    chains: usize,
) -> usize {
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
        let mut memory: Vec<_> = (0..320).map(|n: u32| seed.wrapping_add(n.wrapping_mul(0x9e3779b9))).collect();
        let mut expected = memory.clone();
        for i in 0..sites {
            expected[64 + i * VLEN..64 + (i + 1) * VLEN].fill(memory[i]);
        }
        if pressure == Engine::Flow {
            expected[128] = memory[0].wrapping_add(PRESSURE_CHAIN as u32);
        } else {
            let start = (64 + sites * VLEN).max(128);
            expected[start..start + chains * VLEN].fill(0);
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
    let slots = if pressure == Engine::Flow { 6 } else { 1 };
    solve_shape(pressure, budget, cap_scratch, enable, fixed, CASES, 1, slots)
}

#[allow(clippy::too_many_arguments)]
fn solve_shape(
    pressure: Engine,
    budget: usize,
    cap_scratch: bool,
    enable: bool,
    fixed: Option<&[usize]>,
    sites: usize,
    chains: usize,
    slots: usize,
) -> (usize, usize, usize) {
    let mut ctx = fixture_with(pressure, sites, chains);
    if enable {
        assert_eq!(super::semantic_splat::offer(&mut ctx, &[]).unwrap(), sites);
    }
    let config = SsaCpsatConfig {
        deterministic_time_limit: Some(1.0),
        scratch_budget: if cap_scratch { budget - 1 } else { 0 },
        scratch_pools: budget == TIGHT_SCRATCH_BUDGET,
        force_zero_gap: true,
        enable_valu_shift: false,
        verbose: false,
        machine: MachineConfig { valu_slots: slots as _, ..Default::default() },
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
    if chains == 1 {
        assert_eq!(result.status, CpsatStatus::Optimal);
    }
    eprintln!("native result {:?} incumbent {} bound {:?}", result.status, result.makespan, result.lb_cycles);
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
    if chains == 1 {
        assert_eq!(mask_ops, if splats > 0 { VLEN / 2 } else { 0 });
    }
    let peak = replay(&ctx.ops, pressure, budget, ctx.zero_vreg, sites, chains);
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
    let select = ctx.alt_groups[0].implementations[1]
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
    ctx.ops.extend(ctx.alt_groups[0].implementations[1].ops.iter().cloned());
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

#[test]
fn independent_earlier_template_order_edge_keeps_broadcast_inline() {
    let mut ctx = fixture(Engine::Valu);
    let broadcasts = ctx.ops.iter().filter(|op| op.opcode == Opcode::Vbroadcast).cloned().collect::<Vec<_>>();
    let mut template = broadcasts[0].clone();
    template.id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
    let output = crate::types::VReg::vector(ctx.vreg_count);
    ctx.vreg_count += 1;
    template.dest = Some(output);
    template.dep_ids.insert(broadcasts[1].id);
    use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
    let initial = broadcasts[0].dest.unwrap();
    ctx.alt_groups.push(AltGroup {
        inline_ops: vec![broadcasts[0].id],
        outputs: vec![initial],
        implementations: vec![
            AltImpl { name: "original".into(), ops: vec![], outputs: vec![initial] },
            AltImpl { name: "ordered".into(), ops: vec![template], outputs: vec![output] },
        ],
        address_bindings: vec![],
        conditional_scratch_input: None,
    });
    assert_eq!(super::semantic_splat::offer(&mut ctx, &[]).unwrap(), CASES - 2);
    assert!(ctx.alt_groups.iter().all(|group| !group.inline_ops.contains(&broadcasts[1].id)));
}

#[test]
fn stock_machine_parallel_valu_chains() {
    let sites = 12;
    for (name, enable, fixed) in
        [("original", false, None), ("forced", true, Some(vec![1; sites])), ("open", true, None)]
    {
        let result = solve_shape(Engine::Valu, 256, true, enable, fixed.as_deref(), sites, 6, 6);
        eprintln!("six VALU {name}: {result:?}");
    }
}

#[test]
fn external_floor_is_scoped_to_real_alternating_offers() {
    use crate::cpsat_scheduler::config::CertifiedLowerBound;
    for block in [false, true] {
        let mut ctx = fixture(Engine::Valu);
        if block {
            for op in &mut ctx.ops {
                if op.opcode == Opcode::Vbroadcast {
                    op.live_out = true;
                }
            }
        }
        let count = super::semantic_splat::offer(&mut ctx, &[]).unwrap();
        assert_eq!(count, if block { 0 } else { CASES });
        let result = schedule_ssa_cpsat(
            &ctx.ops,
            SsaCpsatConfig {
                machine: MachineConfig { valu_slots: 1, ..Default::default() },
                enable_valu_shift: false,
                deterministic_time_limit: Some(1.0),
                force_zero_gap: true,
                verbose: false,
                tuning: CpsatTuning {
                    workers: 1,
                    random_seed: Some(0),
                    objective: CpsatObjective::Makespan,
                    makespan_lower_bound: Some(CertifiedLowerBound {
                        value: 26,
                        ssa_sha256: None,
                        certificate_sha256: None,
                    }),
                    ..Default::default()
                },
                ..Default::default()
            },
            SsaCpsatHints { alt_groups: Some(&ctx.alt_groups), ..Default::default() },
            None,
        );
        if !block {
            assert_eq!(
                result.unwrap_err(),
                "a certified makespan lower bound cannot be used with structural alternatives"
            );
        } else {
            let s = result.unwrap().unwrap();
            assert_eq!((s.status, s.makespan, s.lb_cycles), (CpsatStatus::Optimal, 26, Some(26)));
        }
    }
}
