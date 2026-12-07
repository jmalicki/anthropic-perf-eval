//! Replace a packed row of scalar selects with a typed temporary Tree table.

use crate::kernel_builder::memory_contract::{benchmark, check_store_legality, MemoryContract, RegionMap};
use crate::kernel_builder::pipeline::passes::transform::TransformOutcome;
use crate::kernel_builder::SsaProgram;
use crate::types::{ConstEncoding, Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::graph::SsaGraph;
use super::surgery::{Finished, Stamp, Surgery};
use super::temporary_memory::TemporaryMemory;
use super::values::{Address, MemoryLayout, ValueFacts};

struct Site {
    at: usize,
    predicate: VReg,
    input: [VReg; 2],
    output: [VReg; VLEN],
}

fn find_site(graph: &SsaGraph<'_>, at: usize) -> Option<Site> {
    let selects = graph.ops.get(at..at + VLEN)?;
    let [Operand::VReg(predicate), ..] = selects[0].srcs[..] else { return None };
    if !predicate.is_scalar() {
        return None;
    }
    let mut input = None;
    let mut output = [VReg::scalar(0); VLEN];
    for (lane, op) in selects.iter().enumerate() {
        let [Operand::VReg(cond), Operand::VReg(yes), Operand::VReg(no)] = op.srcs[..] else { return None };
        let dst = op.dest?;
        if op.engine != Engine::Flow
            || op.opcode != Opcode::Select
            || cond != predicate
            || !dst.is_scalar()
            || op.keep_live.is_some()
            || op.live_out
            || !graph.is_live(at + lane)
            || graph.element_of(dst).is_some()
        {
            return None;
        }
        let row =
            [no, yes].map(|word| graph.element_of(word).filter(|&(_, index)| lane == index).map(|(vector, _)| vector));
        let [Some(lo), Some(hi)] = row else { return None };
        if input.is_some_and(|previous| previous != [lo, hi]) {
            return None;
        }
        input = Some([lo, hi]);
        output[lane] = dst;
    }
    let input = input?;
    if input[0] == input[1]
        || input.iter().any(|&v| !v.is_vector() || !graph.def_index(v).is_some_and(|index| index < at))
    {
        return None;
    }
    Some(Site { at, predicate, input, output })
}

fn packet_access(opcode: Opcode, addr: VReg, value: VReg, location: MemLocation) -> SsaOp {
    let mut op = if opcode == Opcode::Vload {
        SsaOp::new(0, Engine::Load, opcode, Some(value), vec![Operand::VReg(addr)])
    } else {
        SsaOp::new(0, Engine::Store, opcode, None, vec![Operand::VReg(addr), Operand::VReg(value)])
    };
    op.mem_loc = Some(location);
    op
}

pub(crate) fn apply(
    program: SsaProgram,
    nodes: usize,
    batch: usize,
    contract: &MemoryContract,
    regions: &dyn RegionMap,
) -> Result<(SsaProgram, TransformOutcome), String> {
    let unchanged = |program, reason: String| {
        let summary = format!("snapshot table: {reason}");
        Ok((program, TransformOutcome { sites: 0, summary, refused: Some(reason) }))
    };
    if contract.problem != benchmark::PROBLEM || !contract.may_borrow(benchmark::TREE) {
        return unchanged(program, "the active memory contract does not permit a Tree borrow".into());
    }
    if let Err(reason) = Surgery::check(&program) {
        return unchanged(program, reason);
    }
    if program.ops.iter().any(|op| {
        op.trace_id.is_some()
            || op.live_out
            || op.earliest_issue.is_some()
            || !op.vselect_only_deps.is_empty()
            || !op.fma_only_deps.is_empty()
            || op.packet_address_alternative
            || op.vstore_padding != 0
            || op.engine == Engine::Barrier
            || matches!(
                op.opcode,
                Opcode::Div
                    | Opcode::Cdiv
                    | Opcode::Mod
                    | Opcode::Jump
                    | Opcode::CondJump
                    | Opcode::Halt
                    | Opcode::Pause
                    | Opcode::DebugPrint
                    | Opcode::Barrier
                    | Opcode::SelectChoice
                    | Opcode::DemandedPacketSelect
            )
    }) {
        return unchanged(
            program,
            "requires a closed, unplaced straight-line program without trapping or guarded operations".into(),
        );
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let Some(site) = (0..program.ops.len()).find_map(|at| find_site(&graph, at)) else {
        return unchanged(program, "no live packed row of scalar selects".into());
    };
    // The scheduler dispatches the first two menu entries to LOAD and FLOW,
    // regardless of the enumeration variants. Then the bounded memory query
    // proves the actual values and authenticates all tagged suppliers.
    if !program.ops.iter().all(|op| match (op.opcode, op.const_alternatives.as_deref()) {
        (Opcode::ConstChoice, Some([ConstEncoding::Load, ConstEncoding::AddImm { .. }, alu @ ..])) => {
            alu.iter().all(|entry| entry.alu_opcode().is_some())
        }
        (Opcode::ConstChoice, _) => false,
        (_, menu) => menu.is_none(),
    }) {
        return unchanged(program, "requires canonical constant encoding menus".into());
    }
    let proof = match TemporaryMemory::analyze_bounded(&program, nodes, batch) {
        Ok(proof) => proof,
        Err(reason) => return unchanged(program, reason.0),
    };
    let layout = MemoryLayout::problem_with_tree(nodes, batch);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let Some(tree) = program.ops[..site.at]
        .iter()
        .filter_map(|op| op.dest)
        .flat_map(|v| std::iter::once(v).chain(graph.group_lanes(v).into_iter().flatten().copied()))
        .find(|&v| v.is_scalar() && facts.address(&graph, v) == Some(Address { word: layout.tree_word, offset: 0 }))
    else {
        return unchanged(program, "no available Tree base".into());
    };
    let offsets = [0, VLEN as i64];
    let blocks = offsets.map(|offset| MemLocation::block(MemRegion::Tree, offset, VLEN as u32));
    // At the seven-word ABI the entry VLOAD physically reads Tree[0] as
    // lane 7. If it owns the Tree base lane, both staged store addresses
    // depend on that VLOAD, even though its Header tag is disjoint.
    let address_supplier = graph
        .element_of(tree)
        .and_then(|(vector, _)| graph.def_index(vector))
        .filter(|&index| facts.is_entry_header_vload(index));
    for block in blocks {
        if let Err(reason) = proof.check_snapshot(block, address_supplier) {
            return unchanged(program, reason.0);
        }
    }

    let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&program.ops[site.at]) };
    let mut edit = Surgery::new(program)?;
    let second = super::memory_bank_select::fixed_address(&mut edit, site.at, tree, offsets[1], &stamp);
    let rows = [tree, second];
    let snapshots = rows.map(|_| edit.fresh(true));
    for ((addr, snapshot), block) in rows.into_iter().zip(snapshots).zip(blocks) {
        edit.insert_before(site.at, packet_access(Opcode::Vload, addr, snapshot, block), &stamp);
    }
    for ((addr, input), block) in rows.into_iter().zip(site.input).zip(blocks) {
        edit.insert_before(site.at, packet_access(Opcode::Vstore, addr, input, block), &stamp);
    }
    let chosen = edit.fresh(false);
    edit.insert_before(
        site.at,
        SsaOp::new(
            0,
            Engine::Flow,
            Opcode::Select,
            Some(chosen),
            vec![Operand::VReg(site.predicate), Operand::VReg(rows[1]), Operand::VReg(rows[0])],
        ),
        &stamp,
    );
    let (selected, lanes) = edit.fresh_decomposed_vector();
    let selected_location = MemLocation {
        region: MemRegion::Tree,
        offset: MemOffset::Pair { first: offsets[0], second: offsets[1] },
        width: VLEN as u32,
    };
    edit.insert_before(site.at, packet_access(Opcode::Vload, chosen, selected, selected_location), &stamp);
    for ((addr, snapshot), block) in rows.into_iter().zip(snapshots).zip(blocks) {
        edit.insert_before(site.at, packet_access(Opcode::Vstore, addr, snapshot, block), &stamp);
    }
    for (lane, (dst, replacement)) in site.output.into_iter().zip(lanes).enumerate() {
        edit.replace_uses(dst, replacement);
        edit.remove(site.at + lane);
    }

    match edit.finish_or_refuse()? {
        Finished::Done(program, _) => {
            check_store_legality(&program.ops, contract, regions)?;
            let summary = format!("snapshot table: routed {VLEN} scalar selects through two restored Tree packets");
            Ok((program, TransformOutcome { sites: 1, summary, refused: None }))
        }
        Finished::Refused(program, reason) => unchanged(program, reason),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::{ProblemSpec, TransformKind};
    use crate::kernel_builder::memory_contract::benchmark::BenchmarkRegions;
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext, StoreContract};
    use crate::kernel_builder::transform::{
        interp, tests::clone_program, tests::raw_program, tests_lowered_fixture::replay_lowered_fixture,
    };
    use crate::kernel_builder::SsaEmitContext;
    use std::sync::Arc;

    const REGIONS: BenchmarkRegions = BenchmarkRegions { n_nodes: 63, batch_size: 64 };

    fn fixture(stores_per_stream: usize) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let [tree, indices, values] = [4, 5, 6].map(|offset| {
            let pointer = emit.emit_const_choice(offset);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, offset));
            emit.emit_load(pointer)
        });
        if stores_per_stream > 0 {
            let stride = emit.emit_const_choice(1);
            let values_start = emit.emit_add_imm(values, 16);
            let mut streams = [(indices, MemRegion::Indices, 0), (values_start, MemRegion::Values, 16)];
            for i in 0..stores_per_stream {
                for (addr, region, start) in &mut streams {
                    emit.set_next_mem_loc(MemLocation::word(*region, *start + i as i64));
                    emit.emit_store(*addr, indices);
                    if i + 1 < stores_per_stream {
                        *addr = emit.emit_alu(Opcode::Add, *addr, stride);
                    }
                }
            }
        }
        let [lo, hi] = [16, 24].map(|offset| {
            let address = emit.emit_add_imm(tree, offset);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, offset, VLEN as u32));
            emit.emit_vload(address)
        });
        let observed = [0, 8].map(|offset| emit.emit_add_imm(tree, offset));
        let destinations: Vec<_> = (0..10).map(|offset| emit.emit_add_imm(values, offset)).collect();
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
        let predicate = emit.emit_load(values);
        let [lo_lanes, hi_lanes] = [lo, hi].map(|v| emit.decompose_vector(v));
        let selected: Vec<_> =
            (0..VLEN).map(|lane| emit.emit_select(predicate, hi_lanes[lane], lo_lanes[lane])).collect();
        for (lane, reg) in selected.into_iter().enumerate() {
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, lane as i64));
            emit.emit_store(destinations[lane], reg);
        }
        for (index, address) in observed.into_iter().enumerate() {
            // These post-select reads must see the entry words, even if the compiler
            // schedules them ahead of independent users of the selected packet.
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, (index * VLEN) as i64));
            let entry = emit.emit_load(address);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, (VLEN + index) as i64));
            emit.emit_store(destinations[VLEN + index], entry);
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

    fn context(program: SsaProgram, transformed: bool) -> PipelineContext {
        let mut config = PipelineConfig::default();
        config.compiler.transform_n_nodes = Some(REGIONS.n_nodes);
        config.compiler.transform_batch_size = Some(REGIONS.batch_size);
        if transformed {
            config.compiler.transforms = vec![TransformKind::SnapshotTable];
        }
        let mut ctx = PipelineContext::new(program, config);
        ctx.memory_contract =
            Some(StoreContract { contract: benchmark::frame_preserving(), regions: Arc::new(REGIONS) });
        ctx
    }

    fn replay(program: &SsaProgram, context: &PipelineContext) {
        let lowered = context.lowered_ops.as_ref().unwrap();
        for header in [7, 8] {
            let indices = header + REGIONS.n_nodes;
            let values = indices + REGIONS.batch_size;
            for pred in [0, 1, u32::MAX] {
                let mut input: Vec<_> =
                    (0..values + REGIONS.batch_size).map(|v| (v as u32).wrapping_mul(0x736B8073)).collect();
                input[4] = header as u32;
                input[5] = indices as u32;
                input[6] = values as u32;
                input[values] = pred;
                let mut expected = input.clone();
                interp::run(program, &mut expected).unwrap();
                replay_lowered_fixture(lowered, &mut input);
                assert_eq!(input, expected);
            }
        }
    }

    fn forced_store_floor(context: &PipelineContext) -> usize {
        use crate::cpsat_scheduler::bounds::compute_ssa_asap;
        let release = compute_ssa_asap(&context.ops, &Default::default());
        let mut stores: Vec<_> = context.ops.iter().filter(|op| op.writes_memory()).map(|op| release[&op.id]).collect();
        stores.sort_unstable();
        let ports = Engine::Store.slot_limit();
        stores
            .iter()
            .enumerate()
            .map(|(i, &first)| usize::try_from(first).unwrap() + (stores.len() - i).div_ceil(ports))
            .max()
            .unwrap()
    }

    #[test]
    fn schedules_and_replays_both_routes() {
        for stores_per_stream in [0, 24, 40] {
            let program = fixture(stores_per_stream);
            let source_stores: Vec<_> =
                program.ops.iter().filter(|op| op.writes_memory()).map(|op| op.mem_loc.unwrap()).collect();
            for (i, loc) in source_stores.iter().enumerate() {
                assert!(source_stores[..i].iter().all(|earlier| !earlier.may_alias(loc)));
            }
            assert_eq!(source_stores.len(), 2 * stores_per_stream + VLEN + 2);
            let measured = [false, true].map(|transformed| {
                let mut ctx = context(clone_program(&program), transformed);
                ctx.run_greedy_pipeline(true).unwrap();
                if transformed {
                    assert_eq!(ctx.transform_sites, vec![("snapshot-table".into(), 1)]);
                }
                replay(&program, &ctx);
                let store_count =
                    ctx.lowered_ops.as_ref().unwrap().iter().filter(|op| op.engine == Engine::Store).count();
                assert_eq!(store_count, source_stores.len() + if transformed { 4 } else { 0 });
                (ctx.final_metrics.cycles, forced_store_floor(&ctx))
            });
            let [(original, _), (forced, forced_floor)] = measured;
            if stores_per_stream > 0 {
                assert!(original < forced_floor, "original {original} vs forced floor {forced_floor}");
            }
            eprintln!("snapshot table stores_per_stream={stores_per_stream}: original={original}, forced={forced}, forced STORE floor={forced_floor}");
        }
    }

    #[test]
    fn accepts_an_entry_header_vector_lane_as_the_tree_supplier() {
        let source = fixture(0);
        let layout = MemoryLayout::problem_with_tree(REGIONS.n_nodes, REGIONS.batch_size);
        let (header, _) = super::super::header_read::apply_header_read(clone_program(&source), layout).unwrap();
        assert!(!header
            .ops
            .iter()
            .any(|op| { op.opcode == Opcode::Load && op.mem_loc == Some(MemLocation::word(MemRegion::Header, 4)) }));
        let mut ctx = context(header, true);
        ctx.run_greedy_pipeline(true).unwrap();
        assert_eq!(ctx.transform_sites, vec![("snapshot-table".into(), 1)]);
        replay(&source, &ctx);
    }

    #[test]
    fn refuses_unproved_observers_and_protected_storage() {
        use crate::kernel_builder::memory_contract::{FinalRule, RegionRule};
        let mut original = fixture(0);
        let mut strict = benchmark::frame_preserving();
        strict.regions.insert(benchmark::TREE.into(), RegionRule::new(FinalRule::Preserved, false));
        let (retained, outcome) =
            apply(clone_program(&original), REGIONS.n_nodes, REGIONS.batch_size, &strict, &REGIONS).unwrap();
        assert_eq!(outcome.sites, 0);
        assert_eq!(retained.ops.len(), original.ops.len());

        let observer =
            original.ops.iter_mut().find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Tree, 0))).unwrap();
        // A disjoint label cannot justify moving a real observer across the borrow.
        observer.mem_loc = Some(MemLocation::word(MemRegion::Tree, 32));
        let (_, outcome) =
            apply(original, REGIONS.n_nodes, REGIONS.batch_size, &benchmark::frame_preserving(), &REGIONS).unwrap();
        assert_eq!(outcome.sites, 0);
        assert!(outcome.refused.unwrap().contains("no proven footprint"));
    }

    #[test]
    fn refuses_a_possible_fault_after_staging() {
        let mut program = fixture(0);
        let predicate = program
            .ops
            .iter()
            .find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Values, 0)) && op.opcode == Opcode::Load)
            .unwrap()
            .dest
            .unwrap();
        let observer =
            program.ops.iter_mut().find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Tree, 0))).unwrap();
        observer.srcs[0] = Operand::VReg(predicate);
        let (_, outcome) =
            apply(program, REGIONS.n_nodes, REGIONS.batch_size, &benchmark::frame_preserving(), &REGIONS).unwrap();
        assert_eq!(outcome.sites, 0);
        assert!(outcome.refused.unwrap().contains("possible out-of-bounds"));
    }

    #[test]
    fn refuses_malformed_menus_and_counterfeit_constant_suppliers() {
        for malformed_menu in [false, true] {
            let mut program = fixture(0);
            if malformed_menu {
                let literal = program.ops.iter_mut().find(|op| op.produces_constant == Some(4)).unwrap();
                literal.const_alternatives.as_mut().unwrap().push(ConstEncoding::Load);
            } else {
                let pointer = program
                    .ops
                    .iter_mut()
                    .find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Header, 4)))
                    .unwrap();
                // The earlier real 4 does not authenticate this duplicate tag.
                pointer.produces_constant = Some(4);
            }
            let (_, outcome) =
                apply(program, REGIONS.n_nodes, REGIONS.batch_size, &benchmark::frame_preserving(), &REGIONS).unwrap();
            assert_eq!(outcome.sites, 0);
            let expected = if malformed_menu { "canonical constant" } else { "authenticated constant" };
            assert!(outcome.refused.unwrap().contains(expected));
        }
    }

    #[test]
    fn refuses_independent_ordering_at_the_row() {
        let mut program = fixture(0);
        let select = program.ops.iter_mut().find(|op| op.opcode == Opcode::Select).unwrap();
        select.earliest_issue = Some(40);
        let (_, outcome) =
            apply(program, REGIONS.n_nodes, REGIONS.batch_size, &benchmark::frame_preserving(), &REGIONS).unwrap();
        assert_eq!(outcome.sites, 0);
        assert!(outcome.refused.unwrap().contains("unplaced"));
    }

    #[cfg(feature = "cpsat")]
    #[test]
    #[ignore = "matched deterministic solver controls; run under solver slot"]
    fn solves_both_routes_and_retains_faster_schedule() {
        use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatTuning, SymmetryRows};
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;

        for stores_per_stream in [0, 24, 40] {
            let program = fixture(stores_per_stream);
            let cycles = [false, true].map(|transformed| {
                let mut ctx = context(clone_program(&program), transformed);
                ctx.config.compiler.enable_valu_shift = false;
                ctx.config.cpsat = Some(CpSatPipelineConfig {
                    const_choice_mode: ConstChoiceMode::ForceLoad,
                    deterministic_time_limit: Some(2.0),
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
                ctx.run_cpsat_pipeline(true).unwrap();
                if transformed {
                    assert_eq!(ctx.transform_sites, vec![("snapshot-table".into(), 1)]);
                }
                replay(&program, &ctx);
                let cycles = ctx.final_metrics.cycles;
                let extra = ctx.cpsat_extra.unwrap();
                let (stats, status) = extra.solve.unwrap();
                eprintln!("snapshot table stores_per_stream={stores_per_stream}, transformed={transformed}, cycles={cycles}, bound={:?}, status={status:?}, deterministic_time={}", extra.lb_cycles, stats.deterministic_time);
                cycles
            });
            let original_wins = cycles[0] <= cycles[1];
            assert_eq!(original_wins, stores_per_stream > 0);
            eprintln!(
                "snapshot table stores_per_stream={stores_per_stream}, selected={}",
                if original_wins { "original" } else { "snapshot" }
            );
        }
    }

    #[test]
    fn ordinary_native_program_has_no_packed_select_rows() {
        let spec = ProblemSpec { forest_height: 10, n_nodes: 2047, rounds: 16, batch_size: 256, ..Default::default() };
        let native = raw_program(&spec);
        let graph = SsaGraph::new(&native.ops, &native.vector_group_lanes);
        assert!((0..native.ops.len()).all(|at| find_site(&graph, at).is_none()));
    }
}
