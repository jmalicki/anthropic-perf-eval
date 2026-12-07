//! Replace an address pack with equivalent fields of already-live packet reads.

use super::address_bounds::{valid_operand_kinds, AddressBounds};
use super::graph::SsaGraph;
use super::report::RuleReport;
use super::surgery::{Finished, Surgery};
use super::values::{MemoryLayout, ValueFacts};
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

/// Structural contract shared with the scheduler's address binding validation.
pub(crate) fn replaceable_address_producer(op: &SsaOp) -> bool {
    let Some(dest) = op.dest else { return false };
    if op.live_out
        || op.trace_id.is_some()
        || op.keep_live.is_some()
        || op.earliest_issue.is_some()
        || op.packet_address_alternative
    {
        return false;
    }
    match (op.engine, op.opcode, dest.is_vector()) {
        (Engine::Valu, Opcode::MultiplyAdd, true) => true,
        (Engine::Alu, Opcode::Add | Opcode::Sub, false) | (Engine::Flow, Opcode::AddImm, false) => {
            super::pure_cse::supported(op, dest)
        }
        _ => false,
    }
}

fn replacements(
    graph: &SsaGraph,
    bounds: &AddressBounds,
    pack: usize,
    packets: &[(usize, VReg)],
) -> Option<Vec<(usize, VReg, VReg)>> {
    let op = &graph.ops[pack];
    let address_value = op.dest?;
    if !replaceable_address_producer(op) || !graph.is_live(pack) || graph.is_kept_live(address_value) {
        return None;
    }
    let readers = graph.readers(pack);
    if readers.is_empty() {
        return None;
    }
    readers
        .iter()
        .map(|&reader| {
            let load = &graph.ops[reader];
            if load.engine != Engine::Load
                || !matches!(load.opcode, Opcode::Load | Opcode::Vload)
                || load.trace_id.is_some()
                || load.keep_live.is_some()
            {
                return None;
            }
            let [Operand::VReg(address)] = load.srcs.as_slice() else {
                return None;
            };
            let lane = if address_value.is_vector() {
                let (owner, lane) = graph.element_of(*address)?;
                if owner != address_value || graph.def_index(*address).is_some() {
                    return None;
                }
                lane
            } else if *address == address_value {
                0
            } else {
                return None;
            };
            for &(packet, value) in packets.iter().filter(|(packet, _)| *packet < reader) {
                let lanes = graph.group_lanes(value)?;
                for (field, &reg) in lanes.iter().enumerate() {
                    if graph.def_index(reg).is_none()
                        && graph.element_of(reg) == Some((value, field))
                        && bounds.loaded_address_is(packet, field, (address_value, lane))
                    {
                        return Some((reader, *address, reg));
                    }
                }
            }
            None
        })
        .collect()
}

struct AddressPack {
    index: usize,
    replacements: Vec<(usize, VReg, VReg)>,
}

fn find_address_pack(program: &SsaProgram, layout: MemoryLayout) -> Result<Option<AddressPack>, String> {
    if layout.n_nodes.is_none()
        || program
            .ops
            .iter()
            .any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt) || !valid_operand_kinds(op))
    {
        return Err("loaded addresses need a known image shape and supported straight-line SSA".into());
    }
    Surgery::check(program)?;
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    if program.zero_vreg.is_some_and(|zero| graph.def_index(zero).is_some() || graph.element_of(zero).is_some()) {
        return Err("loaded-address proof requires an immutable reserved zero".into());
    }
    let packets: Vec<_> = program
        .ops
        .iter()
        .enumerate()
        .filter_map(|(index, op)| {
            let value = op.dest?;
            (op.engine == Engine::Load
                && op.opcode == Opcode::Vload
                && graph.is_live(index)
                && graph.group_lanes(value).is_some_and(|lanes| lanes.len() == VLEN))
            .then_some((index, value))
        })
        .collect();
    if packets.is_empty() {
        return Ok(None);
    }
    // The address proof uses the SSA literal, so every physical spelling
    // and named supplier must produce that same machine word.
    if !super::constant_proofs::authentic_constant_words(&graph, program.zero_vreg) {
        return Err("cannot authenticate physical literal suppliers for loaded address equality".into());
    }
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let bounds = AddressBounds::compute(&graph, &facts, &layout);
    Ok((0..program.ops.len()).find_map(|index| {
        replacements(&graph, &bounds, index, &packets).map(|replacements| AddressPack { index, replacements })
    }))
}

fn rewrite_pack(program: SsaProgram, pack: &AddressPack) -> Result<Finished, String> {
    let mut edit = Surgery::new(program)?;
    edit.remove(pack.index);
    for &(_, original, field) in &pack.replacements {
        edit.replace_uses(original, field);
    }
    // Equality of the two computed values does not establish that evaluating
    // either address expression terminates. Keep every potentially faulting op.
    edit.finish_preserving_faults()
}

pub(crate) fn apply_loaded_address_field(
    program: SsaProgram,
    layout: MemoryLayout,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "loaded-address-field", ..Default::default() };
    let pack = match find_address_pack(&program, layout) {
        Ok(Some(pack)) => pack,
        Ok(None) => return Ok((program, report)),
        Err(reason) => {
            report.refused = Some(reason);
            return Ok((program, report));
        }
    };
    let site_kind =
        if program.ops[pack.index].dest.is_some_and(|v| v.is_vector()) { "address pack" } else { "scalar address" };
    match rewrite_pack(program, &pack)? {
        Finished::Refused(program, reason) => {
            report.refused = Some(reason);
            Ok((program, report))
        }
        Finished::Done(program, edits) => {
            report.surgery = edits;
            report.sites.insert(site_kind, 1);
            report.add_facts(&[layout.fact()]);
            Ok((program, report))
        }
    }
}

#[cfg(feature = "cpsat")]
pub(crate) fn offer_loaded_address_field(
    ctx: &mut crate::kernel_builder::pipeline::PipelineContext,
) -> Result<usize, String> {
    use crate::cpsat_scheduler::alt_groups::{AddressBinding, AltGroup, AltImpl, Expansion};

    let compiler = &ctx.config.compiler;
    let (Some(nodes), Some(batch)) = (compiler.transform_n_nodes, compiler.transform_batch_size) else {
        return Ok(0);
    };
    // The proof and surgery read an unplaced SSA program. The live program's
    // computed edges and stable op IDs remain in place for scheduling.
    let mut program = SsaProgram {
        ops: ctx.ops.clone(),
        vreg_def: ctx.vreg_def.clone(),
        vreg_count: ctx.vreg_count,
        const_alternatives: ctx.const_alternatives.clone(),
        zero_vreg: ctx.zero_vreg,
        vector_group_lanes: ctx.vector_group_lanes.clone(),
    };
    for op in &mut program.ops {
        op.dep_ids.clear();
        op.mem_deps.clear();
    }
    let Ok(Some(pack)) = find_address_pack(&program, MemoryLayout::problem_with_tree(nodes, batch)) else {
        return Ok(0);
    };
    let group = AltGroup {
        inline_ops: vec![program.ops[pack.index].id],
        outputs: Vec::new(),
        conditional_scratch_input: None,
        address_bindings: pack
            .replacements
            .iter()
            .map(|&(reader, _, field)| AddressBinding { reader_id: program.ops[reader].id, field })
            .collect(),
        implementations: ["computed-addresses", "loaded-addresses"]
            .into_iter()
            .map(|name| AltImpl { name: name.into(), ops: Vec::new(), outputs: Vec::new() })
            .collect(),
    };
    if matches!(rewrite_pack(program, &pack)?, Finished::Refused(..)) {
        return Ok(0);
    }
    ctx.alt_groups.push(group);
    let roots = |op: &crate::types::SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes));
    if !expansion.is_ok_and(|exp| {
        exp.optional
            .iter()
            .zip(&exp.ops)
            .all(|(presence, op)| presence.is_none() || !ctx.greedy_decisions.shifted_ops.contains(&op.id))
    }) {
        ctx.alt_groups.pop();
        return Ok(0);
    }
    Ok(1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::transform::{interp, tests::clone_program};
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemOffset, MemRegion};

    const NODES: usize = 80;
    const BATCH: usize = 32;

    #[derive(Clone, Copy)]
    enum Fixture {
        Equal,
        WrongPointer,
        Overwritten,
        DeadDivision,
        DeadLoad,
        WrittenZero,
    }

    fn fixture(kind: Fixture) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let mut header = |word| {
            let addr = emit.emit_const_choice(word);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
            emit.emit_load(addr)
        };
        let tree = header(4);
        let indices = header(5);
        let values = header(6);
        let plus = |emit: &mut SsaEmitContext, base, offset| {
            if offset == 0 {
                return base;
            }
            let offset = emit.emit_const_choice(offset);
            emit.emit_alu(Opcode::Add, base, offset)
        };

        for record in 0..4 {
            let payload_cell = plus(&mut emit, indices, 8 * record);
            let pointer_cell = plus(&mut emit, indices, 8 * record + 1);
            let payload = emit.emit_const_choice(100 + record);
            let wrong = record == 2 && matches!(kind, Fixture::WrongPointer);
            let pointer = plus(&mut emit, tree, 48 + 8 * record + i64::from(wrong));
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 8 * record));
            emit.emit_store(payload_cell, payload);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 8 * record + 1));
            emit.emit_store(pointer_cell, pointer);
        }
        if matches!(kind, Fixture::Overwritten) {
            let cell = plus(&mut emit, indices, 17);
            let corrupt = plus(&mut emit, tree, 71);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 17));
            emit.emit_store(cell, corrupt);
        }

        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
        let input = emit.emit_vload(values);
        let one = emit.emit_const_choice(1);
        let one = emit.emit_vbroadcast(one);
        let hi = emit.emit_valu(Opcode::Shr, input, one);
        let hi = emit.emit_valu(Opcode::And, hi, one);
        let lo = emit.emit_valu(Opcode::And, input, one);
        let constant_record = matches!(kind, Fixture::DeadDivision | Fixture::DeadLoad | Fixture::WrittenZero);
        let zero = emit.zero_vreg.unwrap();
        let (hi, lo) = if constant_record {
            let zero = emit.emit_vbroadcast(zero);
            (zero, zero)
        } else {
            (hi, lo)
        };
        let stride_hi = emit.emit_const_choice(16);
        let stride_hi = emit.emit_vbroadcast(stride_hi);
        let stride_lo = emit.emit_const_choice(8);
        let stride_lo = emit.emit_vbroadcast(stride_lo);
        let index_base = emit.emit_vbroadcast(indices);
        let index_prefix = emit.emit_fma(hi, stride_hi, index_base);
        let record_addresses = emit.emit_fma(lo, stride_lo, index_prefix);
        let record_lanes = emit.decompose_vector(record_addresses);
        let mut result_terms = Vec::new();
        for addr in record_lanes {
            emit.set_next_mem_loc(MemLocation {
                region: MemRegion::Indices,
                offset: MemOffset::Range { lo: 0, hi: 25 },
                width: 8,
            });
            let packet = emit.emit_vload(addr);
            let lanes = emit.decompose_vector(packet);
            let term = emit.emit_alu(Opcode::Xor, lanes[0], lanes[1]);
            result_terms.push(term);
        }

        let tree_start = plus(&mut emit, tree, 48);
        let tree_start = emit.emit_vbroadcast(tree_start);
        let (target_hi, target_stride) = match kind {
            Fixture::DeadDivision | Fixture::DeadLoad => {
                let scalar_one = emit.emit_const_choice(1);
                let fault = if matches!(kind, Fixture::DeadDivision) {
                    emit.emit_alu(Opcode::Div, scalar_one, zero)
                } else {
                    let outside = emit.emit_const_choice(1024);
                    emit.emit_load(outside)
                };
                let predicate = emit.emit_alu(Opcode::Eq, fault, zero);
                (emit.emit_vbroadcast(predicate), emit.emit_vbroadcast(zero))
            }
            Fixture::WrittenZero => {
                // The packet address has already read the original reserved zero.
                let scalar_one = emit.emit_const_choice(1);
                emit.emit_alu_into(Opcode::Add, zero, scalar_one, zero);
                (emit.emit_vbroadcast_force(zero), one)
            }
            _ => (hi, stride_hi),
        };
        let address_prefix = emit.emit_fma(target_hi, target_stride, tree_start);
        let address_pack = emit.emit_fma(lo, stride_lo, address_prefix);
        let address_lanes = emit.decompose_vector(address_pack);
        let (output, output_lanes) = emit.fresh_vector_group();
        for ((addr, term), dest) in address_lanes.into_iter().zip(result_terms).zip(output_lanes) {
            emit.set_next_mem_loc(MemLocation {
                region: MemRegion::Tree,
                offset: MemOffset::Range { lo: 48, hi: 73 },
                width: 1,
            });
            let loaded = emit.emit_load(addr);
            emit.emit_alu_into(Opcode::Xor, term, loaded, dest);
        }
        let output_address = plus(&mut emit, values, 8);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8, 8));
        emit.emit_vstore(output_address, output);

        SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        }
    }

    fn fmas(program: &SsaProgram) -> usize {
        program.ops.iter().filter(|op| op.opcode == Opcode::MultiplyAdd).count()
    }

    fn scalar_cursor(wrong_field: bool, shared_cursor: bool) -> (SsaProgram, VReg, VReg) {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let mut header = |word| {
            let addr = emit.emit_const_choice(word);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
            emit.emit_load(addr)
        };
        let tree = header(4);
        let indices = header(5);
        let values = header(6);
        let one = emit.emit_const_choice(1);
        let cursor_slot = emit.emit_alu(Opcode::Add, indices, one);
        let offset = emit.emit_const_choice(48 + i64::from(wrong_field));
        let stored_cursor = emit.emit_alu(Opcode::Add, tree, offset);
        let tag = emit.emit_const_choice(73);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
        emit.emit_store(indices, tag);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 1));
        emit.emit_store(cursor_slot, stored_cursor);

        emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
        let packet = emit.emit_vload(indices);
        let fields = emit.decompose_vector(packet);
        let tag_and_cursor = emit.emit_alu(Opcode::Xor, fields[0], fields[1]);
        let offset = emit.emit_const_choice(32);
        let mut computed_cursor = emit.emit_alu(Opcode::Add, tree, offset);
        for _ in 0..16 {
            computed_cursor = emit.emit_alu(Opcode::Add, computed_cursor, one);
        }
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, 48));
        let sampled = emit.emit_load(computed_cursor);
        let result = emit.emit_alu(Opcode::Xor, tag_and_cursor, sampled);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
        emit.emit_store(values, result);
        if shared_cursor {
            let next_output = emit.emit_alu(Opcode::Add, values, one);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, 1));
            emit.emit_store(next_output, computed_cursor);
        }
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        (program, computed_cursor, fields[1])
    }

    #[test]
    fn scalar_cursor_reuse_requires_equality_and_exclusive_address_consumers() {
        for (wrong_field, shared_cursor, matches) in [(false, false, true), (true, false, false), (false, true, false)]
        {
            let (original, computed, field) = scalar_cursor(wrong_field, shared_cursor);
            let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
            let (rewritten, report) = apply_loaded_address_field(clone_program(&original), layout).unwrap();
            assert_eq!(report.n_sites(), usize::from(matches));
            let load =
                rewritten.ops.iter().find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Tree, 48))).unwrap();
            assert_eq!(load.srcs, [Operand::VReg(if matches { field } else { computed })]);
            for (mut input, _) in layouts() {
                let mut expected = input.clone();
                interp::run(&original, &mut expected).unwrap();
                interp::run(&rewritten, &mut input).unwrap();
                assert_eq!(input, expected);
            }
        }
    }

    #[test]
    fn nominal_cursor_offset_must_match_every_physical_encoding() {
        use crate::types::ConstEncoding;
        let (mut source, _, _) = scalar_cursor(false, false);
        let offset = source.ops.iter_mut().find(|op| op.produces_constant == Some(48)).unwrap();
        offset.const_alternatives.as_mut().unwrap().push(ConstEncoding::Add { a_value: 1, b_value: 1 });
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let (_, report) = apply_loaded_address_field(clone_program(&source), layout).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert!(report.refused.unwrap().contains("literal suppliers"));
        #[cfg(feature = "cpsat")]
        {
            use crate::kernel_builder::pipeline::PipelineContext;
            let mut ctx = PipelineContext::new(source, comparison_config(false, true));
            assert_eq!(offer_loaded_address_field(&mut ctx).unwrap(), 0);
            assert!(ctx.alt_groups.is_empty());
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn native_scheduler_can_choose_a_live_scalar_cursor() {
        use crate::kernel_builder::pipeline::PipelineContext;
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;

        let mut objectives = Vec::new();
        for (rewritten, open) in [(false, false), (true, false), (false, true)] {
            let (original, computed, field) = scalar_cursor(false, false);
            let mut ctx = PipelineContext::new(clone_program(&original), comparison_config(rewritten, open));
            ctx.run_cpsat_pipeline(true).unwrap();
            let metrics = ctx.cpsat_extra.as_ref().unwrap();
            let (stats, status) = metrics.solve.as_ref().unwrap();
            let sampled = ctx.ops.iter().find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Tree, 48))).unwrap();
            assert_eq!(sampled.srcs, [Operand::VReg(if rewritten || open { field } else { computed })]);
            if open {
                assert!(ctx
                    .transform_sites
                    .iter()
                    .any(|(rule, count)| rule == "loaded-address-field-choice" && *count == 1));
            }
            for (mut input, _) in layouts() {
                let mut expected = input.clone();
                interp::run(&original, &mut expected).unwrap();
                replay_lowered_fixture(ctx.lowered_ops.as_ref().unwrap(), &mut input);
                assert_eq!(input, expected);
            }
            objectives.push(ctx.final_metrics.cycles);
            eprintln!(
                "scalar cursor forced={rewritten} open={open} cycles={} bound={:?} status={status:?} deterministic_time={:.9}",
                ctx.final_metrics.cycles, metrics.lb_cycles, stats.deterministic_time
            );
        }
        assert!(objectives[1] < objectives[0]);
        assert_eq!(objectives[2], objectives[1]);
    }

    fn layouts() -> impl Iterator<Item = (Vec<u32>, Vec<u32>)> {
        [7, 8].into_iter().flat_map(|header| {
            (0..4).map(move |seed| {
                let indices = header + NODES;
                let values = indices + BATCH;
                let mut input: Vec<_> =
                    (0..values + BATCH).map(|word| (word as u32).wrapping_mul(0x9e3779b9).wrapping_add(seed)).collect();
                input[4..7].copy_from_slice(&[header as u32, indices as u32, values as u32]);
                let mut expected = input.clone();
                for record in 0..4 {
                    expected[indices + 8 * record] = 100 + record as u32;
                    expected[indices + 8 * record + 1] = (header + 48 + 8 * record) as u32;
                }
                for lane in 0..VLEN {
                    let record = (input[values + lane] & 3) as usize;
                    let target = header + 48 + 8 * record;
                    expected[values + 8 + lane] = (100 + record as u32) ^ (target as u32) ^ input[target];
                }
                (input, expected)
            })
        })
    }

    #[test]
    fn declines_vector_address_reuse_for_a_mismatched_physical_literal() {
        use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
        use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
        use crate::types::{AluDeriveInfo, ConstChoiceEncoding, ConstEncoding, SlotVal};

        let mut source = fixture(Fixture::Equal);
        let id_of = |word| source.ops.iter().find(|op| op.produces_constant == Some(word)).unwrap().id;
        let (offset_id, left_op_id, right_op_id) = (id_of(56), id_of(48), id_of(1));
        assert!(left_op_id < offset_id && right_op_id < offset_id);
        let offset = source.ops.iter_mut().find(|op| op.id == offset_id).unwrap();
        let false_menu = ConstEncoding::Add { a_value: 48, b_value: 1 };
        let menu = offset.const_alternatives.as_mut().unwrap();
        assert!(!menu.contains(&false_menu));
        menu.push(false_menu);

        #[cfg(feature = "cpsat")]
        {
            let mut ctx = PipelineContext::new(clone_program(&source), comparison_config(false, true));
            ctx.run_unplaced_pipeline(true).unwrap();
            assert_eq!(offer_loaded_address_field(&mut ctx).unwrap(), 0);
            assert!(ctx.alt_groups.is_empty());
        }

        let lower = |mut program: SsaProgram| {
            // An explicit legal calendar keeps this control independent of
            // whether a particular solve prefers the ALU spelling.
            for (cycle, op) in program.ops.iter_mut().enumerate() {
                op.cycle = cycle as i32;
            }
            let mut ctx = PipelineContext::new(program, PipelineConfig::default());
            ctx.final_metrics.cycles = ctx.ops.len();
            ctx.final_decisions.const_choice_encoding.insert(
                offset_id,
                ConstChoiceEncoding::AluDerive(AluDeriveInfo { left_op_id, right_op_id, opcode: Opcode::Add }),
            );
            ctx.run_pass(&AssignAddressesPass).unwrap();
            ctx.run_pass(&LowerToOpsPass).unwrap();
            let ops = ctx.lowered_ops.unwrap();
            let issue =
                ops.iter().find(|op| op.cycle == ctx.ops.iter().find(|op| op.id == offset_id).unwrap().cycle).unwrap();
            assert_eq!(issue.engine, Engine::Alu);
            assert_eq!(issue.slot[0], SlotVal::Str("+".into()));
            ops
        };

        let original = lower(clone_program(&source));
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let (rewritten, report) = apply_loaded_address_field(source, layout).unwrap();
        let candidate = lower(rewritten);
        for (mut expected, _) in layouts() {
            let tree = expected[4] as usize;
            let indices = expected[5] as usize;
            let values = expected[6] as usize;
            let lane = (0..VLEN).find(|lane| expected[values + lane] & 3 == 1).unwrap();
            let raw = expected[tree + 56];
            let other = expected[tree + 49];
            assert_ne!(raw, other);
            let mut actual = expected.clone();
            replay_lowered_fixture(&original, &mut expected);
            replay_lowered_fixture(&candidate, &mut actual);
            assert_eq!(expected[indices + 9], (tree + 49) as u32);
            assert_eq!(expected[values + VLEN + lane], 101 ^ (tree + 49) as u32 ^ raw);
            assert_eq!(
                actual[values + VLEN + lane],
                expected[values + VLEN + lane],
                "rebound gather changed Tree+56 to Tree+49 on header {tree}"
            );
            assert_eq!(actual, expected);
        }
        assert_eq!(report.n_sites(), 0);
        assert!(report.refused.unwrap().contains("literal suppliers"));
    }

    #[test]
    fn proves_shared_predicates_and_all_four_memory_versions() {
        let original = fixture(Fixture::Equal);
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let (rewritten, report) = apply_loaded_address_field(clone_program(&original), layout).unwrap();
        assert_eq!(report.sites.get("address pack"), Some(&1), "{report:?}");
        assert_eq!(fmas(&original), 4);
        assert_eq!(fmas(&rewritten), 2);
        for opcode in [Opcode::Load, Opcode::Vload, Opcode::Store, Opcode::Vstore] {
            let count = |program: &SsaProgram| program.ops.iter().filter(|op| op.opcode == opcode).count();
            assert_eq!(count(&original), count(&rewritten));
        }
        for (input, reference) in layouts() {
            for program in [&original, &rewritten] {
                let mut memory = input.clone();
                interp::run(program, &mut memory).unwrap();
                assert_eq!(memory, reference);
            }
        }
    }

    #[test]
    fn rejects_incorrect_stored_pointer_and_intervening_alias() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        for kind in [Fixture::WrongPointer, Fixture::Overwritten] {
            let original = fixture(kind);
            let (rewritten, report) = apply_loaded_address_field(clone_program(&original), layout).unwrap();
            assert!(report.sites.is_empty());
            assert_eq!(fmas(&rewritten), fmas(&original));
        }
    }

    #[test]
    fn rejects_ambiguous_packet_lane_writers() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        for across_packets in [false, true] {
            let mut original = fixture(Fixture::Equal);
            let packets: Vec<_> = original
                .ops
                .iter()
                .filter(|op| op.opcode == Opcode::Vload)
                .filter_map(|op| op.dest.filter(|dest| original.vector_group_lanes.contains_key(dest)))
                .collect();
            let field = original.vector_group_lanes[&packets[0]][1];
            let packet = packets[usize::from(across_packets)];
            original.vector_group_lanes.get_mut(&packet).unwrap()[2] = field;
            let (rewritten, report) = apply_loaded_address_field(clone_program(&original), layout).unwrap();
            assert!(
                report.refused.as_deref().is_some_and(|why| why.contains("multiple implicit vector lane writers")),
                "{report:?}"
            );
            assert!(report.sites.is_empty());
            let (input, _) = layouts().next().unwrap();
            let mut original_memory = input.clone();
            let mut rewritten_memory = input;
            interp::run(&original, &mut original_memory).unwrap();
            interp::run(&rewritten, &mut rewritten_memory).unwrap();
            assert_eq!(rewritten_memory, original_memory);
        }
    }

    #[test]
    fn preserves_faults_and_refuses_a_written_reserved_zero() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        for kind in [Fixture::DeadDivision, Fixture::DeadLoad] {
            let original = fixture(kind);
            let (rewritten, report) = apply_loaded_address_field(clone_program(&original), layout).unwrap();
            assert!(report.refused.as_deref().is_some_and(|why| why.contains("would drop protected op")), "{report:?}");
            assert!(report.sites.is_empty());
            let (input, _) = layouts().next().unwrap();
            let original_fault = interp::run(&original, &mut input.clone()).unwrap_err();
            assert_eq!(interp::run(&rewritten, &mut input.clone()).unwrap_err(), original_fault);
        }

        let original = fixture(Fixture::WrittenZero);
        let (rewritten, report) = apply_loaded_address_field(clone_program(&original), layout).unwrap();
        assert_eq!(report.refused.as_deref(), Some("loaded-address proof requires an immutable reserved zero"));
        assert!(report.sites.is_empty());
        let (mut input, _) = layouts().next().unwrap();
        let tree = input[4] as usize;
        let values = input[6] as usize;
        let observed = 100 ^ ((tree + 48) as u32) ^ input[tree + 49];
        let with_original_field = 100 ^ ((tree + 48) as u32) ^ input[tree + 48];
        assert_ne!(observed, with_original_field);
        let mut original_memory = input.clone();
        interp::run(&original, &mut original_memory).unwrap();
        assert_eq!(original_memory[values + 8..values + 16], [observed; VLEN]);
        interp::run(&rewritten, &mut input).unwrap();
        assert_eq!(input, original_memory);
    }

    #[cfg(feature = "cpsat")]
    fn comparison_config(rewritten: bool, open: bool) -> crate::kernel_builder::pipeline::PipelineConfig {
        use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatTuning, SymmetryRows};
        use crate::kernel_builder::config::TransformKind;
        use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig};

        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        config.compiler.transform_batch_size = Some(BATCH);
        config.compiler.transform_n_nodes = Some(NODES);
        if rewritten {
            config.compiler.transforms = vec![TransformKind::LoadedAddressField];
        }
        config.cpsat = Some(CpSatPipelineConfig {
            const_choice_mode: ConstChoiceMode::ForceLoad,
            force_zero_gap: true,
            deterministic_time_limit: Some(4.0),
            verbose: false,
            tuning: CpsatTuning {
                workers: 1,
                random_seed: Some(0),
                objective: CpsatObjective::Makespan,
                loaded_address_field_choice: open,
                greedy_alap_slack: None,
                symmetry_rows: SymmetryRows::None,
                ..Default::default()
            },
            ..Default::default()
        });
        config
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn scheduling_each_bound_arm_preserves_effects_and_full_memory() {
        use crate::cpsat_scheduler::alt_groups::{apply_resolution, AltGroup, AltImpl, Expansion};
        use crate::cpsat_scheduler::{schedule_ssa_cpsat, CpsatStatus, SsaCpsatHints};
        use crate::kernel_builder::memory_deps::materialize_memory_dependencies;
        use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
        use crate::kernel_builder::pipeline::PipelineContext;
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
        use crate::schedule_constraints::ScheduleConstraint;
        use crate::types::{MemEdgeKind, SlotVal, SsaOp};

        let effects = |ops: &[crate::types::SsaOp]| {
            ops.iter()
                .filter(|op| matches!(op.opcode, Opcode::Load | Opcode::Vload | Opcode::Store | Opcode::Vstore))
                .map(|op| (op.id, op.opcode, op.dest, op.mem_loc, op.mem_deps.clone()))
                .collect::<Vec<_>>()
        };
        for (choice, expected_cycles, include_pause) in [(0, 21, false), (1, 22, false), (1, 22, true)] {
            let mut ctx = PipelineContext::new(fixture(Fixture::Equal), comparison_config(false, false));
            ctx.run_unplaced_pipeline(true).unwrap();
            assert_eq!(offer_loaded_address_field(&mut ctx).unwrap(), 1);
            let pause = include_pause.then(|| {
                let id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
                ctx.ops.insert(0, SsaOp::new(id, Engine::Flow, Opcode::Pause, None, Vec::new()));
                id
            });
            if let Some(id) = pause {
                let roots = |op: &SsaOp| op.engine == Engine::Store;
                let pack = ctx.alt_groups[0].inline_ops[0];
                let prefix = ctx.ops.iter().find(|op| op.id == pack).unwrap().srcs[2].as_vreg().unwrap();
                for shared in [false, true] {
                    for memory_edge in [false, true] {
                        let mut ordered = ctx.ops.clone();
                        let producer = ordered.iter_mut().find(|op| op.dest == Some(prefix)).unwrap();
                        if memory_edge {
                            producer.mem_deps.push((id, MemEdgeKind::Waw));
                        } else {
                            producer.dep_ids.insert(id);
                        }
                        if shared {
                            // An independent mandatory consumer keeps the prefix
                            // live even when the selected target addresses stop reading it.
                            ordered.last_mut().unwrap().keep_live = Some(vec![prefix]);
                        }
                        let error = Expansion::build(&ordered, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes))
                            .unwrap_err();
                        assert!(error.contains("would remove explicit precedence"), "{error}");
                    }
                }

                let mut groups = ctx.alt_groups.clone();
                groups.push(AltGroup {
                    inline_ops: vec![id],
                    outputs: Vec::new(),
                    conditional_scratch_input: None,
                    address_bindings: Vec::new(),
                    implementations: ["pause", "omit"]
                        .into_iter()
                        .map(|name| AltImpl { name: name.into(), ops: Vec::new(), outputs: Vec::new() })
                        .collect(),
                });
                let error = Expansion::build(&ctx.ops, &groups, &roots, Some(&ctx.vector_group_lanes)).unwrap_err();
                assert!(error.contains("cannot mix with optional effects"), "{error}");
            }
            let mut original = ctx.ops.clone();
            materialize_memory_dependencies(&mut original).unwrap();
            let original_effects = effects(&original);
            let mut solve = schedule_ssa_cpsat(
                &ctx.ops,
                ctx.config.cpsat.as_ref().unwrap().to_full_kernel_config(ctx.cpsat_scratch_budget()),
                SsaCpsatHints {
                    vector_group_lanes: Some(&ctx.vector_group_lanes),
                    zero_reserved: true,
                    alt_groups: Some(&ctx.alt_groups),
                    fixed_alt_choices: Some(&[choice]),
                    ..Default::default()
                },
                None,
            )
            .unwrap()
            .unwrap();
            assert_eq!(solve.status, CpsatStatus::Optimal);
            assert_eq!(solve.makespan, expected_cycles);
            assert_eq!(solve.lb_cycles, Some(expected_cycles));
            assert_eq!(solve.alt_resolution.as_ref().unwrap().chosen, [choice]);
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
            assert_eq!(effects(&ctx.ops), original_effects);
            assert_eq!(ctx.ops.iter().find(|op| op.opcode == Opcode::Pause).map(|op| op.id), pause);
            for binding in &ctx.alt_groups[0].address_bindings {
                let reader = ctx.ops.iter().position(|op| op.id == binding.reader_id).unwrap();
                assert_eq!(ctx.ops[reader].srcs == [Operand::VReg(binding.field)], choice == 1);
                let packet = ctx
                    .ops
                    .iter()
                    .position(|op| {
                        op.dest
                            .and_then(|v| ctx.vector_group_lanes.get(&v))
                            .is_some_and(|lanes| lanes.contains(&binding.field))
                    })
                    .unwrap();
                assert_eq!(
                    solve.schedule_constraints.contains(&ScheduleConstraint::Precedence {
                        consumer_idx: reader,
                        dep_idx: packet,
                        result_offset: 1,
                        dep_is_shifted: false,
                    }),
                    choice == 1
                );
            }
            ctx.final_metrics.cycles = solve.makespan;
            ctx.final_decisions.const_choice_encoding = solve.const_choice_encoding;
            ctx.run_pass(&AssignAddressesPass).unwrap();
            ctx.run_pass(&LowerToOpsPass).unwrap();
            let lowered = ctx.lowered_ops.as_ref().unwrap();
            assert_eq!(lowered.iter().map(|op| op.cycle).max().unwrap() as usize + 1, expected_cycles);
            let data_ops: Vec<_> = lowered
                .iter()
                .filter(|op| !matches!(&op.slot[0], SlotVal::Str(name) if name == "pause"))
                .cloned()
                .collect();
            assert_eq!(lowered.len() - data_ops.len(), usize::from(include_pause));
            for (mut input, expected) in layouts() {
                replay_lowered_fixture(&data_ops, &mut input);
                assert_eq!(input, expected);
            }
            eprintln!(
                "fixed address binding {choice}, cycles={expected_cycles}, det_time={:.9}",
                solve.solve_stats.unwrap().deterministic_time
            );
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn schedules_and_physically_replays_fixed_and_open_programs() {
        use crate::cpsat_scheduler::CpsatStatus;
        use crate::kernel_builder::pipeline::PipelineContext;
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;

        let mut scratch = None;
        for (rewritten, open) in [(false, false), (true, false), (false, true)] {
            let program = fixture(Fixture::Equal);
            let proof = find_address_pack(&program, MemoryLayout::problem_with_tree(NODES, BATCH)).unwrap().unwrap();
            let original_addresses: Vec<_> =
                proof.replacements.iter().map(|&(reader, address, _)| (program.ops[reader].id, address)).collect();
            let mut context = PipelineContext::new(program, comparison_config(rewritten, open));
            context.run_cpsat_pipeline(true).unwrap();
            if open {
                assert!(context
                    .transform_sites
                    .iter()
                    .any(|(rule, count)| rule == "loaded-address-field-choice" && *count == 1));
                assert_eq!(original_addresses.len(), VLEN);
                for (reader_id, address) in original_addresses {
                    let op = context.ops.iter().find(|op| op.id == reader_id).unwrap();
                    assert_eq!(op.opcode, Opcode::Load);
                    assert_eq!(op.srcs, [Operand::VReg(address)]);
                }
            }
            let metrics = context.cpsat_extra.as_ref().unwrap();
            let (stats, status) = metrics.solve.as_ref().unwrap();
            assert_eq!(*status, CpsatStatus::Optimal);
            let makespan = context.final_metrics.cycles;
            assert_eq!(makespan, if rewritten { 22 } else { 21 });
            assert_eq!(metrics.lb_cycles, Some(makespan));
            let budget = metrics.cpsat_scratch_budget.unwrap();
            assert_eq!(*scratch.get_or_insert(budget), budget);
            let lowered = context.lowered_ops.as_ref().unwrap();
            assert_eq!(lowered.iter().map(|op| op.cycle).max().unwrap() as usize + 1, makespan);
            assert_eq!(
                context.ops.iter().filter(|op| op.opcode == Opcode::MultiplyAdd).count(),
                if rewritten { 2 } else { 4 }
            );
            for (mut input, expected) in layouts() {
                replay_lowered_fixture(lowered, &mut input);
                assert_eq!(input, expected);
            }
            eprintln!(
                "loaded address field rewritten={rewritten} open={open} makespan={makespan} scratch={budget} det_time={:.9}",
                stats.deterministic_time
            );
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn cached_calibration_addresses_win_for_a_horner_probe() {
        use crate::cpsat_scheduler::alt_groups::{apply_resolution, AddressBinding};
        use crate::cpsat_scheduler::{schedule_ssa_cpsat, CpsatStatus, SsaCpsatHints};
        use crate::kernel_builder::memory_deps::materialize_memory_dependencies;
        use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
        use crate::kernel_builder::pipeline::PipelineContext;
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
        use crate::schedule_constraints::ScheduleConstraint;

        // Four signed channel classes select calibration samples at polynomial
        // offsets. The packet already supplies the sample address to a checksum.
        // The original sample reads nevertheless derive it from the program's
        // coefficient representation.
        const COEFFICIENTS: [i64; 17] = [3, 2, 1, 3, 4, 2, 3, 1, 2, 2, 3, 4, 1, 3, 2, 4, 1];
        const ORIGIN: i64 = 128;
        let offsets: [i64; 4] = std::array::from_fn(|class| {
            let x = class as i64 - 1;
            ORIGIN
                + COEFFICIENTS
                    .iter()
                    .rev()
                    .enumerate()
                    .map(|(degree, coefficient)| coefficient * x.pow(degree as u32))
                    .sum::<i64>()
        });
        let nodes = offsets.iter().copied().max().unwrap() as usize + 1;
        let inputs = || {
            [7, 8].into_iter().flat_map(|header| {
                (0..4).map(move |seed| {
                    let records = header + nodes;
                    let values = records + BATCH;
                    let mut in_memory: Vec<_> = (0..values + BATCH)
                        .map(|word| (word as u32).wrapping_mul(0x9e3779b9).wrapping_add(seed))
                        .collect();
                    in_memory[4..7].copy_from_slice(&[header as u32, records as u32, values as u32]);
                    let mut expected = in_memory.clone();
                    for (class, &offset) in offsets.iter().enumerate() {
                        expected[records + 8 * class] = 51 + class as u32;
                        expected[records + 8 * class + 1] = (header as i64 + offset) as u32;
                    }
                    for lane in 0..VLEN {
                        let class = (in_memory[values + lane] & 3) as usize;
                        let sample = (header as i64 + offsets[class]) as usize;
                        expected[values + 8 + lane] =
                            (51 + class as u32).wrapping_add(sample as u32).wrapping_add(in_memory[sample]);
                    }
                    (in_memory, expected)
                })
            })
        };
        let program = || {
            let mut emit = SsaEmitContext::new();
            emit.reserve_zero_vreg();
            let mut header = |word| {
                let addr = emit.emit_const_choice(word);
                emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
                emit.emit_load(addr)
            };
            let samples = header(4);
            let records = header(5);
            let values = header(6);
            let scalar_offset = |emit: &mut SsaEmitContext, base, offset| {
                let constant = emit.emit_const_choice(offset);
                emit.emit_alu(Opcode::Add, base, constant)
            };
            for (class, &sample_offset) in offsets.iter().enumerate() {
                let record = 8 * class as i64;
                let cell = scalar_offset(&mut emit, records, record);
                let field = scalar_offset(&mut emit, records, record + 1);
                let payload = emit.emit_const_choice(51 + class as i64);
                let pointer = scalar_offset(&mut emit, samples, sample_offset);
                emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, record));
                emit.emit_store(cell, payload);
                emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, record + 1));
                emit.emit_store(field, pointer);
            }

            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
            let channels = emit.emit_vload(values);
            let vector_constant = |emit: &mut SsaEmitContext, value| {
                let constant = emit.emit_const_choice(value);
                emit.emit_vbroadcast(constant)
            };
            let one = vector_constant(&mut emit, 1);
            let two = vector_constant(&mut emit, 2);
            let eight = vector_constant(&mut emit, 8);
            let high_bit = emit.emit_valu(Opcode::Shr, channels, one);
            let high_bit = emit.emit_valu(Opcode::And, high_bit, one);
            let low_bit = emit.emit_valu(Opcode::And, channels, one);
            let classes = emit.emit_fma(high_bit, two, low_bit);
            let record_base = emit.emit_vbroadcast(records);
            let packet_start = emit.emit_fma(classes, eight, record_base);
            let packet_addresses = emit.decompose_vector(packet_start);
            let mut checksum_terms = Vec::new();
            for address in packet_addresses {
                emit.set_next_mem_loc(MemLocation {
                    region: MemRegion::Indices,
                    offset: MemOffset::Range { lo: 0, hi: 25 },
                    width: VLEN as u32,
                });
                let packet = emit.emit_vload(address);
                let fields = emit.decompose_vector(packet);
                checksum_terms.push(emit.emit_alu(Opcode::Add, fields[0], fields[1]));
            }

            let x = emit.emit_valu(Opcode::Sub, classes, one);
            let mut polynomial = vector_constant(&mut emit, COEFFICIENTS[0]);
            for &coefficient in &COEFFICIENTS[1..] {
                let addend = vector_constant(&mut emit, coefficient);
                polynomial = emit.emit_fma(polynomial, x, addend);
            }
            let sample_origin = scalar_offset(&mut emit, samples, ORIGIN);
            let sample_origin = emit.emit_vbroadcast(sample_origin);
            let pack = emit.emit_fma(polynomial, one, sample_origin);
            let sample_addresses = emit.decompose_vector(pack);
            let (result, result_lanes) = emit.fresh_vector_group();
            for ((sample, term), lane) in sample_addresses.into_iter().zip(checksum_terms).zip(result_lanes) {
                emit.set_next_mem_loc(MemLocation {
                    region: MemRegion::Tree,
                    offset: MemOffset::Range { lo: offsets.iter().copied().min().unwrap(), hi: nodes as i64 },
                    width: 1,
                });
                let sample = emit.emit_load(sample);
                emit.emit_alu_into(Opcode::Add, term, sample, lane);
            }
            let result_base = scalar_offset(&mut emit, values, 8);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8, VLEN as u32));
            emit.emit_vstore(result_base, result);
            SsaProgram {
                ops: emit.ops,
                vreg_def: emit.vreg_def,
                vreg_count: emit.next_vreg_id,
                const_alternatives: emit.const_alternatives,
                zero_vreg: emit.zero_vreg,
                vector_group_lanes: emit.vector_group_lanes,
            }
        };

        let config = |open| {
            let mut config = comparison_config(false, open);
            config.compiler.transform_n_nodes = Some(nodes);
            config
        };
        let memory_effects = |ops: &[crate::types::SsaOp]| {
            ops.iter()
                .filter(|op| op.is_memory_op())
                .map(|op| (op.id, op.opcode, op.dest, op.mem_loc, op.mem_deps.clone()))
                .collect::<Vec<_>>()
        };
        let mut baseline = PipelineContext::new(program(), config(false));
        baseline.run_unplaced_pipeline(true).unwrap();
        assert_eq!(offer_loaded_address_field(&mut baseline).unwrap(), 1);
        let bindings = &baseline.alt_groups[0].address_bindings;
        assert_eq!(bindings.len(), VLEN);
        materialize_memory_dependencies(&mut baseline.ops).unwrap();
        let original_effects = memory_effects(&baseline.ops);
        let verify =
            |ctx: &PipelineContext, bindings: &[AddressBinding], constraints: &[ScheduleConstraint], selected| {
                assert_eq!(memory_effects(&ctx.ops), original_effects);
                for binding in bindings {
                    let reader = ctx.ops.iter().position(|op| op.id == binding.reader_id).unwrap();
                    assert_eq!(ctx.ops[reader].srcs == [Operand::VReg(binding.field)], selected == 1);
                    let packet = ctx
                        .ops
                        .iter()
                        .position(|op| {
                            op.dest
                                .and_then(|dest| ctx.vector_group_lanes.get(&dest))
                                .is_some_and(|lanes| lanes.contains(&binding.field))
                        })
                        .unwrap();
                    assert_eq!(
                        constraints.contains(&ScheduleConstraint::Precedence {
                            consumer_idx: reader,
                            dep_idx: packet,
                            result_offset: 1,
                            dep_is_shifted: false,
                        }),
                        selected == 1
                    );
                    if selected == 1 {
                        assert!(ctx.ops[packet].cycle < ctx.ops[reader].cycle);
                    }
                }
                let lowered = ctx.lowered_ops.as_ref().unwrap();
                assert_eq!(lowered.iter().map(|op| op.cycle).max().unwrap() as usize + 1, ctx.final_metrics.cycles);
                for (mut memory, expected) in inputs() {
                    replay_lowered_fixture(lowered, &mut memory);
                    assert_eq!(memory, expected);
                }
            };

        let mut results = Vec::new();
        for fixed in [Some(0), Some(1), None] {
            let mut ctx = PipelineContext::new(program(), config(false));
            ctx.run_unplaced_pipeline(true).unwrap();
            assert_eq!(offer_loaded_address_field(&mut ctx).unwrap(), 1);
            let budget = ctx.cpsat_scratch_budget();
            let mut solve = schedule_ssa_cpsat(
                &ctx.ops,
                ctx.config.cpsat.as_ref().unwrap().to_full_kernel_config(budget),
                SsaCpsatHints {
                    vector_group_lanes: Some(&ctx.vector_group_lanes),
                    zero_reserved: ctx.zero_vreg.is_some(),
                    alt_groups: Some(&ctx.alt_groups),
                    fixed_alt_choices: fixed.as_ref().map(std::slice::from_ref),
                    ..Default::default()
                },
                None,
            )
            .unwrap()
            .unwrap();
            assert_eq!(solve.status, CpsatStatus::Optimal);
            assert_eq!(solve.lb_cycles, Some(solve.makespan));
            let resolution = solve.alt_resolution.as_ref().unwrap();
            let selected = resolution.chosen[0];
            assert_eq!(selected, fixed.unwrap_or(1));
            apply_resolution(
                &mut ctx.ops,
                &mut ctx.vreg_def,
                &ctx.alt_groups,
                Some(&ctx.vector_group_lanes),
                &solve.cycle_assignments,
                Some(resolution),
                &mut solve.schedule_constraints,
                &mut Vec::new(),
            )
            .unwrap();
            ctx.final_metrics.cycles = solve.makespan;
            ctx.final_decisions.const_choice_encoding = solve.const_choice_encoding;
            ctx.run_pass(&AssignAddressesPass).unwrap();
            ctx.run_pass(&LowerToOpsPass).unwrap();
            verify(&ctx, bindings, &solve.schedule_constraints, selected);
            let fmas = ctx.ops.iter().filter(|op| op.opcode == Opcode::MultiplyAdd).count();
            let deterministic_time = solve.solve_stats.unwrap().deterministic_time;
            eprintln!("calibration lookup fixed={fixed:?} selected={selected} cycles={} bound={:?} scratch={budget} fmas={fmas} det_time={deterministic_time:.9}",
                solve.makespan, solve.lb_cycles);
            results.push((solve.makespan, budget, fmas));
        }
        assert_eq!(results, [(30, 1535, 19), (23, 1535, 2), (23, 1535, 2)]);

        let mut pipeline = PipelineContext::new(program(), config(true));
        pipeline.run_cpsat_pipeline(true).unwrap();
        assert!(pipeline
            .transform_sites
            .iter()
            .any(|(rule, count)| rule == "loaded-address-field-choice" && *count == 1));
        let metrics = pipeline.cpsat_extra.as_ref().unwrap();
        let (stats, status) = metrics.solve.as_ref().unwrap();
        assert_eq!(*status, CpsatStatus::Optimal);
        assert_eq!(metrics.lb_cycles, Some(23));
        assert_eq!(pipeline.final_metrics.cycles, 23);
        assert_eq!(metrics.cpsat_scratch_budget, Some(1535));
        verify(&pipeline, bindings, &metrics.schedule_constraints, 1);
        eprintln!(
            "calibration lookup public pipeline selected=1 cycles=23 bound=23 scratch=1535 det_time={:.9}",
            stats.deterministic_time
        );
    }
}
