//! Reduced, already-populated packet interface. See the independent archived-SSA
//! lineage receipt for these two D5 rows and the four D7 address fields.

use crate::cpsat_scheduler::alt_groups::{apply_resolution, AltGroup, AltImpl};
use crate::cpsat_scheduler::{
    schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatTuning, SsaCpsatHints, SymmetryRows,
};
use crate::kernel_builder::memory_contract::{benchmark, check_store_legality};
use crate::kernel_builder::memory_deps::materialize_memory_dependencies;
use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
use crate::kernel_builder::{SsaEmitContext, SsaProgram};
use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::tests_lowered_fixture::replay_lowered_fixture;

const NODES: usize = 511;
const BATCH: usize = 256;
const ROWS: [usize; 2] = [0, 16];
const TREE: [i64; 2] = [74, 255];
const MASK: u32 = 0xB55A4F09;
// The reduced fragment publishes eight results in a block disjoint from the
// conservative hull of the inherited full-width D7 reads.
const OUTPUT: usize = 160;

fn vector_const(e: &mut SsaEmitContext, value: i64) -> VReg {
    let scalar = e.emit_const_choice(value);
    e.emit_vbroadcast(scalar)
}

#[derive(Clone, Copy)]
struct StoredField {
    target: VReg,
    offset: i64,
    backing: VReg,
    backing_offset: i64,
    pointer: VReg,
}

struct Template {
    ops: Vec<SsaOp>,
    next_op: usize,
    next_vreg: u32,
}

impl Template {
    fn emit(&mut self, engine: Engine, opcode: Opcode, dest: Option<VReg>, src: &[VReg], loc: Option<MemLocation>) {
        let mut op = SsaOp::new(self.next_op, engine, opcode, dest, src.iter().copied().map(Operand::VReg).collect());
        op.mem_loc = loc;
        self.next_op += 1;
        self.ops.push(op);
    }

    fn value(&mut self, engine: Engine, opcode: Opcode, vector: bool, src: &[VReg], loc: Option<MemLocation>) -> VReg {
        let dest = if vector { VReg::vector(self.next_vreg) } else { VReg::scalar(self.next_vreg) };
        self.next_vreg += 1;
        self.emit(engine, opcode, Some(dest), src, loc);
        dest
    }

    fn select(&mut self, bit: VReg, yes: VReg, no: VReg) -> VReg {
        self.value(Engine::Flow, Opcode::Vselect, true, &[bit, yes, no], None)
    }

    fn fma(&mut self, factor: VReg, stride: VReg, base: VReg) -> VReg {
        self.value(Engine::Valu, Opcode::MultiplyAdd, true, &[factor, stride, base], None)
    }

    fn clear(&mut self) -> Vec<SsaOp> {
        std::mem::take(&mut self.ops)
    }
}

fn inputs(staged: bool) -> (SsaProgram, AltGroup, Option<(usize, Vec<[usize; 2]>)>) {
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
    let mut backing = Vec::new();
    let mask = staged.then(|| e.emit_const_choice(i64::from(MASK)));
    if let Some(mask) = mask {
        for (row, &start) in TREE.iter().enumerate() {
            let mut fields = Vec::new();
            for q in 0..4 {
                let offset = start + 3 + q as i64;
                let backing_offset = 224 + (4 * row + q) as i64;
                let target = e.emit_add_imm(tree, offset);
                let backing = e.emit_add_imm(values, backing_offset);
                let pointer = e.emit_add_imm(slab, (120 + 3 * (4 * ROWS[row] + 3 - q)) as i64);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, offset));
                let old = e.emit_load(target);
                let encoded = e.emit_alu(Opcode::Xor, old, mask);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Values, backing_offset));
                e.emit_store(backing, encoded);
                fields.push(StoredField { target, offset, backing, backing_offset, pointer });
            }
            backing.push(fields);
        }
    }
    let ptr = e.emit_vselect(flags[0], row_base[1], row_base[0]);
    let packet_addresses = e.decompose_vector(ptr);
    let carried: [_; 4] = std::array::from_fn(|_| e.fresh_vector_group());
    let mut packets = Vec::new();
    let first_packet = e.ops.len();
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
    let inline_ops =
        e.ops[inline_start..].iter().filter(|op| !staged || op.dest != Some(digit)).map(|op| op.id).collect();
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

    let mut template = Template {
        ops: Vec::new(),
        next_op: e.ops.iter().map(|op| op.id).max().unwrap() + 1,
        next_vreg: e.next_vreg_id,
    };
    let mut implementations = vec![AltImpl { name: "arithmetic".into(), ops: vec![], outputs: vec![address] }];
    let mut boundaries = Vec::new();
    let alternatives: &[(&str, &[usize])] = if staged {
        &[("one-field", &[0]), ("two-fields", &[0, 2]), ("four-fields", &[0, 1, 2, 3])]
    } else {
        &[("four-fields", &[0, 1, 2, 3])]
    };
    for &(name, fields) in alternatives {
        for row in &backing {
            for &field in fields {
                let source = row[field];
                template.emit(
                    Engine::Store,
                    Opcode::Store,
                    None,
                    &[source.target, source.pointer],
                    Some(MemLocation::word(MemRegion::Tree, source.offset)),
                );
            }
        }
        let placed = template.ops.len();
        let out = match fields {
            [0] => template.fma(digit, stride, carried[0].0),
            [0, 2] => {
                let base = template.select(flags[1], carried[2].0, carried[0].0);
                template.fma(flags[2], stride, base)
            }
            _ => {
                let left = template.select(flags[2], carried[1].0, carried[0].0);
                let right = template.select(flags[2], carried[3].0, carried[2].0);
                template.select(flags[1], right, left)
            }
        };
        let retirement = template.ops.len();
        for row in &backing {
            for &field in fields {
                let source = row[field];
                let encoded = template.value(
                    Engine::Load,
                    Opcode::Load,
                    false,
                    &[source.backing],
                    Some(MemLocation::word(MemRegion::Values, source.backing_offset)),
                );
                let value = template.value(Engine::Alu, Opcode::Xor, false, &[encoded, mask.unwrap()], None);
                template.emit(
                    Engine::Store,
                    Opcode::Store,
                    None,
                    &[source.target, value],
                    Some(MemLocation::word(MemRegion::Tree, source.offset)),
                );
            }
        }
        let mut ops = template.clear();
        let definitions: std::collections::HashMap<_, _> =
            ops.iter().filter_map(|op| Some((op.dest?, op.id))).collect();
        for op in &mut ops {
            for reg in op.reads().collect::<Vec<_>>() {
                if let Some(&id) = e.vreg_def.get(&reg).or_else(|| definitions.get(&reg)) {
                    op.dep_ids.insert(id);
                } else {
                    op.dep_ids.extend(e.vector_group_lanes[&reg].iter().map(|lane| e.vreg_def[lane]));
                }
            }
        }
        boundaries.push([placed, retirement]);
        implementations.push(AltImpl { name: name.into(), ops, outputs: vec![out] });
    }
    let group = AltGroup {
        inline_ops,
        outputs: vec![address],
        address_bindings: vec![],
        conditional_scratch_input: None,
        implementations,
    };
    let program = SsaProgram {
        ops: e.ops,
        vreg_def: e.vreg_def,
        vreg_count: e.next_vreg_id,
        const_alternatives: e.const_alternatives,
        zero_vreg: e.zero_vreg,
        vector_group_lanes: e.vector_group_lanes,
    };
    (program, group, staged.then_some((first_packet, boundaries)))
}

fn guarded_memory_edges(ctx: &mut PipelineContext, mut group: AltGroup, first: usize, cuts: &[[usize; 2]]) -> AltGroup {
    let common = ctx.ops.len();
    let common_index: std::collections::HashMap<_, _> = ctx.ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
    let regions = benchmark::BenchmarkRegions { n_nodes: NODES, batch_size: BATCH };
    let contract = benchmark::frame_preserving();
    for (implementation, &[placed, retirement]) in group.implementations[1..].iter_mut().zip(cuts) {
        // Only the original logical placement/restore order is a frame proof.
        // CP-SAT guards the derived edge by each endpoint's issue presence.
        let mut projected = Vec::new();
        projected.extend_from_slice(&ctx.ops[..first]);
        projected.extend_from_slice(&implementation.ops[..placed]);
        projected.extend_from_slice(&ctx.ops[first..common]);
        projected.extend_from_slice(&implementation.ops[retirement..]);
        check_store_legality(&projected, &contract, &regions).unwrap();
        materialize_memory_dependencies(&mut projected).unwrap();
        for op in projected {
            if let Some(&idx) = common_index.get(&op.id) {
                let mem_deps = &mut ctx.ops[idx].mem_deps;
                mem_deps.extend(op.mem_deps);
                mem_deps.sort_unstable();
                mem_deps.dedup();
            } else {
                // An edge to an absent transaction from another alternative
                // is never needed in this projected program.
                let target = implementation.ops.iter_mut().find(|target| target.id == op.id).unwrap();
                target.mem_deps = op.mem_deps;
            }
        }
    }
    group
}

fn replay(ops: &[crate::types::Op], staged: bool) {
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
            if !staged {
                for q in 0..4 {
                    memory[tree + 3 + q] = (slab + 120 + 3 * (4 * row + 3 - q)) as u32;
                }
            }
        }
        let mut expected = memory.clone();
        if staged {
            for (row, &tree) in TREE.iter().enumerate() {
                for field in 0..4 {
                    expected[values + 224 + 4 * row + field] = memory[header + tree as usize + 3 + field] ^ MASK;
                }
            }
        }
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
            let target = slab + 120 + 3 * (4 * ROWS[row] + 3 - (2 * first + second));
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
    solve_choices(false, &[Some([0]), Some([1]), None]);
}

#[test]
#[ignore = "uses deterministic native CP-SAT; run under solver slot"]
fn solve_packet_producer_and_consumer_choices() {
    solve_choices(true, &[Some([0]), Some([1]), Some([2]), Some([3]), None]);
}

fn solve_choices(staged: bool, choices: &[Option<[usize; 1]>]) {
    for &choice in choices {
        let (program, mut group, producer) = inputs(staged);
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
        if let Some((first_packet, cuts)) = producer {
            group = guarded_memory_edges(&mut ctx, group, first_packet, &cuts);
        }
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
        let retained = if staged { [0, 1, 2, 4][selected] } else { [0, 4][selected] };
        assert_eq!(retention_copies, retained * VLEN);
        let tree_stores = ctx
            .ops
            .iter()
            .filter(|op| op.writes_memory() && op.mem_loc.is_some_and(|loc| loc.region == MemRegion::Tree))
            .count();
        assert_eq!(tree_stores, if staged { 4 * retained } else { 0 });
        ctx.final_metrics.cycles = solve.makespan;
        ctx.final_decisions.const_choice_encoding = solve.const_choice_encoding;
        ctx.run_pass(&AssignAddressesPass).unwrap();
        ctx.run_pass(&LowerToOpsPass).unwrap();
        replay(&ctx.lowered_ops.unwrap(), staged);
        eprintln!(
            "packet interface staged={staged} fixed={choice:?} chosen={selected} retention={retention_copies} tree_stores={tree_stores} cycles={} bound={:?} status={:?} dtime={}",
            solve.makespan,
            solve.lb_cycles,
            solve.status,
            solve.solve_stats.unwrap().deterministic_time
        );
    }
}
