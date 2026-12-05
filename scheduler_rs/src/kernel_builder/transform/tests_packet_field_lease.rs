//! Reduced, already-populated packet interface. See the independent archived-SSA
//! lineage receipt for these two D5 rows and the four D7 address fields.

use crate::cpsat_scheduler::alt_groups::{apply_resolution, AltGroup, AltImpl};
use crate::cpsat_scheduler::{
    schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatTuning, SsaCpsatHints, SymmetryRows,
};
use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
use crate::kernel_builder::{SsaEmitContext, SsaProgram};
use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::tests_lowered_fixture::replay_lowered_fixture;

const NODES: usize = 511;
const BATCH: usize = 256;
const ROWS: [usize; 2] = [0, 16];
const TREE: [i64; 2] = [74, 255];
// The reduced fragment publishes eight results in a block disjoint from the
// conservative hull of the inherited full-width D7 reads.
const OUTPUT: usize = 160;

fn vector_const(e: &mut SsaEmitContext, value: i64) -> VReg {
    let scalar = e.emit_const_choice(value);
    e.emit_vbroadcast(scalar)
}

fn inputs() -> (SsaProgram, AltGroup) {
    let mut e = SsaEmitContext::new();
    let zero = e.reserve_zero_vreg();
    let [tree, slab, values] = [4, 5, 6].map(|word| {
        let addr = e.emit_const_choice(word);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
        e.emit_load(addr)
    });
    let one = vector_const(&mut e, 1);
    let flags = [0, 8, 16].map(|offset| {
        let addr = e.emit_add_imm(values, offset);
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, offset, 8));
        let raw = e.emit_vload(addr);
        e.emit_valu(Opcode::And, raw, one)
    });
    let row_base = TREE.map(|start| {
        let addr = e.emit_add_imm(tree, start);
        e.emit_vbroadcast(addr)
    });
    let ptr = e.emit_vselect(flags[0], row_base[1], row_base[0]);
    let packet_addresses = e.decompose_vector(ptr);
    let carried: [_; 4] = std::array::from_fn(|_| e.fresh_vector_group());
    let mut packets = Vec::new();
    for (lane, addr) in packet_addresses.into_iter().enumerate() {
        e.set_next_mem_loc(MemLocation {
            region: MemRegion::Tree,
            offset: MemOffset::Pair { first: TREE[0], second: TREE[1] },
            width: 8,
        });
        let packet = e.emit_vload(addr);
        packets.push(packet);
        let words = e.decompose_vector(packet);
        for (field, (_, out)) in carried.iter().enumerate() {
            // Same issue constraint as an anchor field: issue before next
            // overlapping packet of this parity clobbers this lane.
            e.emit_alu_into(Opcode::Add, words[3 + field], zero, out[lane]);
        }
    }

    let mut selected_words = [zero; VLEN];
    for parity in 0..2 {
        let inputs = std::array::from_fn(|i| packets[2 * i + parity]);
        let output = e.emit_demanded_packet_select(flags[1], inputs, parity, false);
        let aliases = e.decompose_vector(output);
        for lane in (parity..VLEN).step_by(2) {
            selected_words[lane] = aliases[lane];
        }
    }

    let d7_bases = ROWS.map(|row| {
        let base = e.emit_add_imm(slab, (120 + 3 * (4 * row + 3)) as i64);
        e.emit_vbroadcast(base)
    });
    let two = vector_const(&mut e, 2);
    let stride = vector_const(&mut e, -3);
    let inline_start = e.ops.len();
    let base = e.emit_vselect(flags[0], d7_bases[1], d7_bases[0]);
    let digit = e.emit_fma(flags[1], two, flags[2]);
    let address = e.emit_fma(digit, stride, base);
    let inline_ops = e.ops[inline_start..].iter().map(|op| op.id).collect();
    let lanes = e.decompose_vector(address);
    for (lane, addr) in lanes.into_iter().enumerate() {
        e.set_next_mem_loc(MemLocation {
            region: MemRegion::InputStorage { batch_size: BATCH },
            offset: MemOffset::Range { lo: 120, hi: 322 },
            width: VLEN as u32,
        });
        let descendant = e.emit_vload(addr);
        let child = e.decompose_vector(descendant)[0];
        let mixed = e.emit_alu(Opcode::Xor, selected_words[lane], child);
        let offset = (OUTPUT + lane) as i64;
        let dest = e.emit_add_imm(values, offset);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, offset));
        e.emit_store(dest, mixed);
    }

    let first_id = e.ops.iter().map(|op| op.id).max().unwrap() + 1;
    let first_temp = e.next_vreg_id;
    let [left, right, target] = [first_temp, first_temp + 1, first_temp + 2].map(VReg::vector);
    let arms = [
        (left, [flags[2], carried[1].0, carried[0].0]),
        (right, [flags[2], carried[3].0, carried[2].0]),
        (target, [flags[1], right, left]),
    ];
    let template = arms
        .into_iter()
        .enumerate()
        .map(|(i, (dest, src))| {
            let mut op =
                SsaOp::new(first_id + i, Engine::Flow, Opcode::Vselect, Some(dest), src.map(Operand::VReg).to_vec());
            for reg in src {
                if let Some(&id) = e.vreg_def.get(&reg) {
                    op.dep_ids.insert(id);
                } else if let Some(lanes) = e.vector_group_lanes.get(&reg) {
                    op.dep_ids.extend(lanes.iter().map(|lane| e.vreg_def[lane]));
                } else {
                    assert!(reg == left || reg == right);
                    op.dep_ids.insert(first_id + usize::from(reg == right));
                }
            }
            op
        })
        .collect();
    let group = AltGroup {
        inline_ops,
        outputs: vec![address],
        address_bindings: vec![],
        implementations: vec![
            AltImpl { name: "arithmetic".into(), ops: vec![], outputs: vec![address] },
            AltImpl { name: "packet-fields".into(), ops: template, outputs: vec![target] },
        ],
    };
    let program = SsaProgram {
        ops: e.ops,
        vreg_def: e.vreg_def,
        vreg_count: e.next_vreg_id,
        const_alternatives: e.const_alternatives,
        zero_vreg: e.zero_vreg,
        vector_group_lanes: e.vector_group_lanes,
    };
    (program, group)
}

fn replay(ops: &[crate::types::Op]) {
    for header in [7, 8] {
        let slab = header + NODES;
        let values = slab + BATCH;
        let mut memory: Vec<_> =
            (0..values + BATCH).map(|word| (word as u32).wrapping_mul(0x6E305648).wrapping_add(1)).collect();
        memory[4] = header as u32;
        memory[5] = slab as u32;
        memory[6] = values as u32;
        for (i, &row) in ROWS.iter().enumerate() {
            let tree = header + TREE[i] as usize;
            for field in 0..3 {
                memory[tree + field] = memory[slab + 24 + 3 * row + field];
            }
            for q in 0..4 {
                memory[tree + 3 + q] = (slab + 120 + 3 * (4 * row + 3 - q)) as u32;
            }
        }
        let mut expected = memory.clone();
        for lane in 0..VLEN {
            let row = (lane >> 2) & 1;
            let first = (lane >> 1) & 1;
            let second = lane & 1;
            memory[values + lane] = row as u32;
            memory[values + 8 + lane] = first as u32;
            memory[values + 16 + lane] = second as u32;
            expected[values + lane] = row as u32;
            expected[values + 8 + lane] = first as u32;
            expected[values + 16 + lane] = second as u32;
            let tree = header + TREE[row] as usize;
            let child = memory[tree + 1 - first];
            let target = memory[tree + 3 + 2 * first + second] as usize;
            expected[values + OUTPUT + lane] = child ^ memory[target];
        }
        replay_lowered_fixture(ops, &mut memory);
        assert_eq!(memory, expected);
    }
}

/// The open arm charges retention and selection within the common table
/// interface. Placement and final restoration are accounted separately.
#[test]
#[ignore = "uses deterministic native CP-SAT; run under solver slot"]
fn solve_packet_lineage_original_forced_and_open() {
    for choice in [Some([0]), Some([1]), None] {
        let (program, group) = inputs();
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        config.cpsat = Some(CpSatPipelineConfig {
            const_choice_mode: ConstChoiceMode::ForceLoad,
            deterministic_time_limit: Some(0.75),
            force_zero_gap: true,
            tuning: CpsatTuning {
                workers: 1,
                random_seed: Some(0),
                objective: CpsatObjective::Makespan,
                greedy_alap_slack: None,
                symmetry_rows: SymmetryRows::None,
                ..Default::default()
            },
            ..Default::default()
        });
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_unplaced_pipeline(false).unwrap();
        ctx.alt_groups.push(group);
        let mut solve = schedule_ssa_cpsat(
            &ctx.ops,
            ctx.config.cpsat.as_ref().unwrap().to_full_kernel_config(ctx.cpsat_scratch_budget()),
            SsaCpsatHints {
                vector_group_lanes: Some(&ctx.vector_group_lanes),
                zero_reserved: true,
                alt_groups: Some(&ctx.alt_groups),
                fixed_alt_choices: choice.as_ref().map(|c| &c[..]),
                ..Default::default()
            },
            None,
        )
        .unwrap()
        .unwrap();
        let selected = solve.alt_resolution.as_ref().unwrap().chosen[0];
        if let Some(fixed) = choice {
            assert_eq!(selected, fixed[0]);
        }
        apply_resolution(
            &mut ctx.ops,
            &mut ctx.vreg_def,
            &ctx.alt_groups,
            Some(&ctx.vector_group_lanes),
            &solve.cycle_assignments,
            solve.alt_resolution.as_ref(),
            &mut solve.schedule_constraints,
            &mut Vec::new(),
        )
        .unwrap();
        let retention_copies = ctx.ops.iter().filter(|op| op.engine == Engine::Alu && op.opcode == Opcode::Add).count();
        assert_eq!(retention_copies, usize::from(selected == 1) * 4 * VLEN);
        ctx.final_metrics.cycles = solve.makespan;
        ctx.final_decisions.const_choice_encoding = solve.const_choice_encoding;
        ctx.run_pass(&AssignAddressesPass).unwrap();
        ctx.run_pass(&LowerToOpsPass).unwrap();
        replay(&ctx.lowered_ops.unwrap());
        eprintln!(
            "packet interface fixed={choice:?} chosen={selected} retention={retention_copies} cycles={} bound={:?} status={:?} dtime={}",
            solve.makespan,
            solve.lb_cycles,
            solve.status,
            solve.solve_stats.unwrap().deterministic_time
        );
    }
}
