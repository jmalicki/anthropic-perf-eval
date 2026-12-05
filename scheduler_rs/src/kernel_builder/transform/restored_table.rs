//! Pre-scheduling candidate for sharing a finite row choice across scalar fields.
//!
//! This first case handles two rows. Layout discovery supplies disjoint tree slots
//! and existing slab versions for restoration. Only exact SSA selects with a
//! common predicate qualify; both the original and candidate remain schedulable.

use crate::kernel_builder::memory_contract::{check_store_legality, MemoryContract, RegionMap};
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::{valid_operand_kinds, AddressBounds};
use super::graph::SsaGraph;
use super::surgery::{Stamp, Surgery};
use super::values::{Address, MemoryLayout, ValueFacts};

/// A fixed, already populated slab slot. The existing scalar mask must recover
/// the entry tree word; the final-state checker verifies the version and value.
#[derive(Clone, Copy)]
pub(super) struct Backing {
    pub(super) addr: VReg,
    pub(super) xor_mask: Option<VReg>,
}

pub(super) struct Layout<'a> {
    pub(super) start: [i64; 2],
    pub(super) backing: [&'a [Backing]; 2],
}

pub(super) struct Candidate {
    pub(super) program: SsaProgram,
    pub(super) cost_delta: [i64; 5],
}

fn demand(op: &SsaOp) -> Option<(VReg, [VReg; 2], VReg)> {
    let [Operand::VReg(pred), Operand::VReg(yes), Operand::VReg(no)] = op.srcs[..] else {
        return None;
    };
    (op.opcode == Opcode::Select && op.engine == Engine::Flow && op.keep_live.is_none() && op.trace_id.is_none())
        .then_some((pred, [no, yes], op.dest?))
}

fn annotate(mut op: SsaOp, mem: MemLocation) -> SsaOp {
    op.mem_loc = Some(mem);
    op
}

/// The caller chooses a consecutive sequence of demands and proposes the layout.
/// This validates the original graph and emits a complete competing program.
pub(super) fn candidate(
    program: SsaProgram,
    shape: (usize, usize),
    first: usize,
    table: Layout<'_>,
    contract: &MemoryContract,
    regions: &dyn RegionMap,
) -> Result<Candidate, String> {
    Surgery::check(&program)?;
    let (nodes, batch) = shape;
    if 8 + nodes as u128 + 2 * batch as u128 > 1u128 << 32 {
        return Err("arrays exceed the address space".into());
    }
    let width = table.backing[0].len();
    let layout = MemoryLayout::problem_with_tree(nodes, batch);
    let end = first.checked_add(width).filter(|&end| end <= program.ops.len()).ok_or("invalid demand range")?;
    if !(2..=VLEN).contains(&width) || width != table.backing[1].len() {
        return Err("the two rows must have the same number of fields and fit one VLOAD".into());
    }
    let windows = table.start.map(|start| {
        // The unused lanes still issue memory reads, so the entire packet must
        // be in bounds even if only the first fields will be consumed.
        let packet_end = start.checked_add(VLEN as i64)?;
        (0 <= start && packet_end <= nodes as i64).then(|| start..start + width as i64)
    });
    let [Some(left), Some(right)] = windows else { return Err("table rows exceed the tree".into()) };
    if left.end > right.start || left.start >= right.start {
        return Err("table rows must be ordered and disjoint".into());
    }

    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let bounds = AddressBounds::compute(&graph, &facts, &layout);
    let before = |v: VReg| graph.def_index(v).is_some_and(|index| index < first);
    let demands = program.ops[first..end]
        .iter()
        .map(demand)
        .collect::<Option<Vec<_>>>()
        .ok_or("field demands must be scalar selects")?;
    let predicate = demands[0].0;
    if demands.iter().any(|(pred, words, dest)| {
        *pred != predicate
            || !before(*pred)
            || words.iter().any(|&word| !before(word))
            || graph.element_of(*dest).is_some()
    }) {
        return Err("demands do not share one available predicate and available field values".into());
    }

    // Recheck every original access from definitions, never from the annotation
    // alone. In this first case, potentially trapping operations and observations
    // outside the final state make the whole proposal ineligible.
    for (index, op) in program.ops.iter().enumerate() {
        if !valid_operand_kinds(op)
            || matches!(
                op.opcode,
                Opcode::Div
                    | Opcode::Mod
                    | Opcode::Cdiv
                    | Opcode::Jump
                    | Opcode::CondJump
                    | Opcode::Halt
                    | Opcode::Pause
                    | Opcode::DebugPrint
                    | Opcode::LoadOffset
            )
            || op.trace_id.is_some()
        {
            return Err(format!("unsupported or observable op {}", op.id));
        }
        if !op.is_memory_op() {
            continue;
        }
        let addr = op.srcs[0].as_vreg().ok_or("invalid memory address operand")?;
        let loc = op.mem_loc.ok_or("memory operation lacks a footprint")?;
        if op.opcode == Opcode::Load && (0..7).contains(&facts.value(&graph, addr).unwrap_or(-1)) {
            if loc != MemLocation::word(MemRegion::Header, facts.value(&graph, addr).unwrap()) {
                return Err("inconsistent header read footprint".into());
            }
            continue;
        }
        let access_width = if matches!(op.opcode, Opcode::Vload | Opcode::Vstore) { VLEN as i64 } else { 1 };
        let (start, span) = bounds
            .reg(addr)
            .and_then(|bound| bound.array_access(&layout, access_width))
            .ok_or("unproven extent of an original memory access")?;
        let physical = layout
            .fixed_location(start, u32::try_from(span).map_err(|_| "oversized access")?)
            .ok_or("unproven extent of an original memory access")?;
        let annotation = match loc.offset {
            MemOffset::Const(offset) => offset.checked_add(access_width).map(|end| offset..end),
            MemOffset::Range { lo, hi } if hi > lo => hi.checked_add(access_width - 1).map(|end| lo..end),
            _ => None,
        };
        if loc.region != physical.region
            || loc.width != access_width as u32
            || !annotation.is_some_and(|range| range.start <= start.offset && range.end >= start.offset + span)
        {
            return Err("inconsistent memory footprint".into());
        }
        if physical.region == MemRegion::Tree {
            if op.writes_memory() {
                return Err("original tree writes require a versioned entry proof".into());
            }
            if (first..end).contains(&index)
                && [&left, &right].into_iter().any(|r| r.start < start.offset + span && start.offset < r.end)
            {
                return Err("original access could observe a staged row".into());
            }
        }
    }

    let tree_base = program.ops[..first]
        .iter()
        .filter_map(|op| op.dest)
        .find(|&reg| facts.address(&graph, reg) == Some(Address { word: layout.tree_word, offset: 0 }))
        .ok_or("tree base unavailable at table setup")?;
    let backing = table.backing.map(|row| {
        row.iter()
            .map(|source| {
                let address = bounds.reg(source.addr)?.array_access(&layout, 1)?;
                let loc = layout.fixed_location(address.0, 1)?;
                if address.1 != 1
                    || !before(source.addr)
                    || !matches!(loc.region, MemRegion::Indices | MemRegion::Values)
                    || source.xor_mask.is_some_and(|reg| !reg.is_scalar() || !before(reg))
                {
                    return None;
                }
                Some(loc)
            })
            .collect::<Option<Vec<_>>>()
    });
    let [Some(left_backing), Some(right_backing)] = backing else { return Err("unproven slab backing".into()) };
    let backing = [left_backing, right_backing];

    let original_cost = slot_counts(&program);
    let mut edit = Surgery::new(program)?;
    let stamp = Stamp::default();
    let mut row_addr = [tree_base; 2];
    for (row, &start) in table.start.iter().enumerate() {
        row_addr[row] = add_before(&mut edit, first, tree_base, start);
    }
    let chosen = edit.fresh(false);
    edit.insert_before(
        first,
        SsaOp::new(
            0,
            Engine::Flow,
            Opcode::Select,
            Some(chosen),
            vec![predicate, row_addr[1], row_addr[0]].into_iter().map(Operand::VReg).collect(),
        ),
        &stamp,
    );

    let (selected, lanes) = edit.fresh_decomposed_vector();
    for (field, ((_, alternatives, dest), lane)) in demands.into_iter().zip(lanes).enumerate() {
        for row in 0..2 {
            let addr = add_before(&mut edit, first, row_addr[row], field as i64);
            let target = MemLocation::word(MemRegion::Tree, table.start[row] + field as i64);
            edit.insert_before(first, make_store(addr, alternatives[row], target), &stamp);

            let source = table.backing[row][field];
            let loaded = edit.fresh(false);
            edit.insert_after(end - 1, make_load(source.addr, loaded, backing[row][field]), &stamp);
            let recovered = if let Some(mask) = source.xor_mask {
                let word = edit.fresh(false);
                edit.insert_after(
                    end - 1,
                    SsaOp::new(
                        0,
                        Engine::Alu,
                        Opcode::Xor,
                        Some(word),
                        vec![Operand::VReg(loaded), Operand::VReg(mask)],
                    ),
                    &stamp,
                );
                word
            } else {
                loaded
            };
            edit.insert_after(end - 1, make_store(addr, recovered, target), &stamp);
        }
        edit.replace_uses(dest, lane);
        edit.remove(first + field);
    }
    let packet_loc = MemLocation {
        region: MemRegion::Tree,
        offset: MemOffset::Pair { first: table.start[0], second: table.start[1] },
        width: VLEN as u32,
    };
    edit.insert_before(
        first,
        annotate(SsaOp::new(0, Engine::Load, Opcode::Vload, Some(selected), vec![Operand::VReg(chosen)]), packet_loc),
        &stamp,
    );

    let (program, _) = edit.finish()?;
    check_store_legality(&program.ops, contract, regions)?;
    let counts = slot_counts(&program);
    let cost_delta = std::array::from_fn(|index| counts[index] - original_cost[index]);
    Ok(Candidate { program, cost_delta })
}

fn slot_counts(program: &SsaProgram) -> [i64; 5] {
    let engines = [Engine::Alu, Engine::Valu, Engine::Load, Engine::Store, Engine::Flow];
    engines.map(|engine| program.ops.iter().filter(|op| op.engine == engine).count() as i64)
}

fn add_before(edit: &mut Surgery, index: usize, base: VReg, offset: i64) -> VReg {
    if offset == 0 {
        return base;
    }
    let addr = edit.fresh(false);
    edit.insert_before(
        index,
        SsaOp::new(0, Engine::Flow, Opcode::AddImm, Some(addr), vec![Operand::VReg(base), Operand::Imm(offset)]),
        &Stamp::default(),
    );
    addr
}

fn make_load(addr: VReg, dest: VReg, loc: MemLocation) -> SsaOp {
    annotate(SsaOp::new(0, Engine::Load, Opcode::Load, Some(dest), vec![Operand::VReg(addr)]), loc)
}

fn make_store(addr: VReg, value: VReg, loc: MemLocation) -> SsaOp {
    annotate(SsaOp::new(0, Engine::Store, Opcode::Store, None, vec![Operand::VReg(addr), Operand::VReg(value)]), loc)
}

#[cfg(all(test, feature = "cpsat"))]
mod tests {
    use super::*;
    use crate::kernel_builder::memory_contract::benchmark::{self, BenchmarkRegions};
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext, StoreContract};
    use crate::kernel_builder::transform::{
        interp, tests::clone_program, tests_lowered_fixture::replay_lowered_fixture,
    };
    use crate::kernel_builder::SsaEmitContext;

    struct Fixture {
        original: SsaProgram,
        first: usize,
        rows: [i64; 2],
        backing: [Vec<Backing>; 2],
        regions: BenchmarkRegions,
    }

    impl Fixture {
        fn candidate(&self, program: SsaProgram) -> Result<Candidate, String> {
            candidate(
                program,
                (self.regions.n_nodes, self.regions.batch_size),
                self.first,
                Layout { start: self.rows, backing: [&self.backing[0], &self.backing[1]] },
                &benchmark::frame_preserving(),
                &self.regions,
            )
        }
    }

    fn fixture(packet: bool, stale: bool, may_trap: bool) -> Fixture {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let header = [4, 5, 6].map(|word| {
            let ptr = e.emit_const_choice(word);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
            e.emit_load(ptr)
        });
        let [tree, slab, values] = header;
        let mask = e.emit_const_choice(0xB55A4F09);
        let rows = if packet { [74, 255] } else { [2, 11] };
        let width = if packet { 7 } else { 2 };
        let mut backing: [Vec<Backing>; 2] = Default::default();
        let mut fields: [Vec<VReg>; 2] = Default::default();
        for (row, start) in rows.into_iter().enumerate() {
            for field in 0..width {
                let source = e.emit_add_imm(tree, start + field);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, start + field));
                let original = e.emit_load(source);
                let saved = e.emit_alu(Opcode::Xor, original, mask);
                let offset = (row as i64) * width + field;
                let address = e.emit_add_imm(slab, offset);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, offset));
                e.emit_store(address, saved);
                backing[row].push(Backing { addr: address, xor_mask: Some(mask) });
                let payload = if packet && field >= 3 {
                    // This is the 3 value / 4 pointer shape from the reduced
                    // benchmark records. The loaded values remain masked.
                    e.emit_add_imm(slab, 20 + 3 * (4 * row as i64 + 6 - field))
                } else if packet {
                    saved
                } else {
                    e.emit_alu(Opcode::Add, saved, mask)
                };
                fields[row].push(payload);
            }
        }
        if stale {
            e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
            e.emit_store(backing[0][0].addr, mask);
        }
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
        let pred = e.emit_load(values);
        if may_trap {
            e.emit_alu(Opcode::Div, mask, pred);
        }
        let first = e.ops.len();
        let selected = (0..width as usize)
            .map(|column| e.emit_select(pred, fields[1][column], fields[0][column]))
            .collect::<Vec<_>>();
        for (field, reg) in selected.into_iter().enumerate() {
            let reg = if packet && field >= 3 {
                e.set_next_mem_loc(MemLocation::word_in(MemRegion::Indices, 20, 42));
                e.emit_load(reg)
            } else {
                reg
            };
            let offset = field as i64;
            let out = e.emit_add_imm(values, offset);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, offset));
            e.emit_store(out, reg);
        }
        Fixture {
            original: SsaProgram {
                ops: e.ops,
                vreg_def: e.vreg_def,
                vreg_count: e.next_vreg_id,
                const_alternatives: e.const_alternatives,
                zero_vreg: e.zero_vreg,
                vector_group_lanes: e.vector_group_lanes,
            },
            first,
            rows,
            backing,
            regions: BenchmarkRegions { n_nodes: if packet { 511 } else { 31 }, batch_size: 48 },
        }
    }

    fn scheduled(program: SsaProgram, fixture: &Fixture) -> PipelineContext {
        let mut context = PipelineContext::new(program, PipelineConfig::default());
        context.memory_contract = Some(StoreContract {
            contract: benchmark::frame_preserving(),
            regions: std::sync::Arc::new(fixture.regions),
        });
        context.run_greedy_pipeline(true).unwrap();
        context
    }

    #[test]
    fn runs_both_rows_and_layouts_through_scheduler() {
        for packet in [false, true] {
            let fixture = fixture(packet, false, false);
            let alternate = fixture.candidate(clone_program(&fixture.original)).unwrap();
            let input = scheduled(clone_program(&fixture.original), &fixture);
            let edited = scheduled(clone_program(&alternate.program), &fixture);
            let input = input.lowered_ops.unwrap();
            let edited = edited.lowered_ops.unwrap();
            let cycles = |ops: &[crate::types::Op]| 1 + ops.iter().map(|op| op.cycle).max().unwrap();
            eprintln!(
                "packet={packet} issue cycles {} -> {}; SSA slot delta {:?}",
                cycles(&input),
                cycles(&edited),
                alternate.cost_delta
            );
            for header in [7, 8] {
                let slab = header + fixture.regions.n_nodes;
                let values = slab + fixture.regions.batch_size;
                for predicate in [0, 1, u32::MAX] {
                    let mut original: Vec<_> = (0..values + fixture.regions.batch_size)
                        .map(|word| (word as u32).wrapping_mul(0xC1A45513))
                        .collect();
                    original[4] = header as u32;
                    original[5] = slab as u32;
                    original[6] = values as u32;
                    original[values] = predicate;
                    let mut expected = original.clone();
                    interp::run(&fixture.original, &mut expected).unwrap();
                    let mut rewritten = original.clone();
                    interp::run(&alternate.program, &mut rewritten).unwrap();
                    assert_eq!(rewritten, expected);
                    let mut baseline = original.clone();
                    replay_lowered_fixture(&input, &mut baseline);
                    assert_eq!(baseline, expected);
                    replay_lowered_fixture(&edited, &mut original);
                    assert_eq!(original, expected);
                }
            }
        }
    }

    #[test]
    #[ignore = "matched deterministic solver comparison; run under solver slot"]
    fn solve_original_and_forced_programs() {
        use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatTuning, SymmetryRows};
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;
        for packet in [false, true] {
            let fixture = fixture(packet, false, false);
            let alternate = fixture.candidate(clone_program(&fixture.original)).unwrap();
            for (name, program) in
                [("original", clone_program(&fixture.original)), ("forced-restored-table", alternate.program)]
            {
                let mut config = PipelineConfig::default();
                config.compiler.enable_valu_shift = false;
                config.compiler.transform_batch_size = Some(fixture.regions.batch_size);
                config.compiler.transform_n_nodes = Some(fixture.regions.n_nodes);
                config.cpsat = Some(CpSatPipelineConfig {
                    const_choice_mode: ConstChoiceMode::ForceLoad,
                    deterministic_time_limit: Some(0.25),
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
                let mut context = PipelineContext::new(program, config);
                context.memory_contract = Some(StoreContract {
                    contract: benchmark::frame_preserving(),
                    regions: std::sync::Arc::new(fixture.regions),
                });
                context.run_cpsat_pipeline(true).unwrap();
                let extra = context.cpsat_extra.unwrap();
                let (stats, status) = extra.solve.unwrap();
                eprintln!(
                    "packet={packet} {name}: cycles={} bound={:?} status={status:?} dtime={}",
                    context.final_metrics.cycles, extra.lb_cycles, stats.deterministic_time
                );
                let lowered = context.lowered_ops.unwrap();
                for header in [7, 8] {
                    let slab = header + fixture.regions.n_nodes;
                    let values = slab + fixture.regions.batch_size;
                    for predicate in [0, 1, u32::MAX] {
                        let mut input: Vec<_> = (0..values + fixture.regions.batch_size)
                            .map(|word| (word as u32).wrapping_mul(0x6E305648))
                            .collect();
                        input[4] = header as u32;
                        input[5] = slab as u32;
                        input[6] = values as u32;
                        input[values] = predicate;
                        let mut expected = input.clone();
                        interp::run(&fixture.original, &mut expected).unwrap();
                        replay_lowered_fixture(&lowered, &mut input);
                        assert_eq!(input, expected);
                    }
                }
            }
        }
    }

    #[test]
    fn rejects_stale_backing_and_potential_traps() {
        for (stale, may_trap, why) in
            [(true, false, "save/restore borrow"), (false, true, "unsupported or observable op")]
        {
            let fixture = fixture(true, stale, may_trap);
            match fixture.candidate(clone_program(&fixture.original)) {
                Ok(_) => panic!("expected refusal for {why}"),
                Err(error) => assert!(error.contains(why), "{error}"),
            }
        }
    }
}
