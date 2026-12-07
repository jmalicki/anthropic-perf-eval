//! Select a shared prefix offset for a three-bit packet address.
//!
//! The address `base + stride * (4*b0 + 2*b1 + b2)` keeps its last
//! multiply-add. Three flow selects replace two exclusive vector index
//! updates. Bias offsets are shared across sites with the same base and stride.
//! Arithmetic is modulo 2^32. Each load retains its original address VReg,
//! memory range and access order. The rule relies on the input graph's
//! memory annotations being sound. It proves equal addresses, so it does
//! not derive new bounds or extend any footprint.

use std::collections::BTreeMap;

use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::super::{SsaProgram, packet_setup::TerminalTwoHop};
use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::select_bits::{BitForm, BitPaths};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{reserved_zero_vector_equality, MemoryLayout, ValueFacts};

const RULE: &str = "affine-packet-address";
const SITE_KIND: &str = "exclusive three-bit packet address";

struct Site {
    address: usize,
    path: usize,
    prefix: usize,
    base_op: usize,
    base: VReg,
    base_scalar: VReg,
    stride: VReg,
    stride_value: u32,
    bits: [VReg; 3],
}

/// Validate the logical operands before running the fact analysis.
/// A raw immediate in a scratch-operand position names a physical slot;
/// it cannot serve as a literal in constant or Boolean-bit propagation.
fn logical_operands(op: &SsaOp) -> bool {
    let srcs = op.srcs.as_slice();
    let scalar = |v: &Operand| v.as_vreg().is_some_and(|v| v.is_scalar());
    let vector = |v: &Operand| v.as_vreg().is_some_and(|v| v.is_vector());
    let scalar_to = op.dest.is_some_and(|v| v.is_scalar());
    let vector_to = op.dest.is_some_and(|v| v.is_vector());
    match (op.engine, op.opcode) {
        (Engine::Barrier, Opcode::Barrier) | (Engine::Flow, Opcode::Pause) => srcs.is_empty() && op.dest.is_none(),
        (Engine::Load, Opcode::Const | Opcode::ConstChoice) => {
            scalar_to && matches!(srcs, [Operand::Imm(_)])
        }
        (Engine::Flow, Opcode::AddImm) => {
            scalar_to && matches!(srcs, [src, Operand::Imm(_)] if scalar(src))
        }
        (Engine::Valu, Opcode::Vbroadcast) | (Engine::Load, Opcode::Vload) => {
            vector_to && matches!(srcs, [src] if scalar(src))
        }
        (Engine::Load, Opcode::Load) => scalar_to && matches!(srcs, [src] if scalar(src)),
        (Engine::Store, Opcode::Store) => {
            op.dest.is_none() && matches!(srcs, [addr, value] if scalar(addr) && scalar(value))
        }
        (Engine::Store, Opcode::Vstore) => {
            op.dest.is_none() && matches!(srcs, [addr, value] if scalar(addr) && vector(value))
        }
        (Engine::Valu, Opcode::MultiplyAdd)
        | (Engine::Flow, Opcode::Vselect | Opcode::SelectChoice) => {
            vector_to && srcs.len() == 3 && srcs.iter().all(vector)
        }
        (Engine::Flow, Opcode::DemandedPacketSelect) => {
            super::super::packet_select::PacketSelect::parse(op).is_ok()
        }
        (Engine::Flow, Opcode::Select) => scalar_to && srcs.len() == 3 && srcs.iter().all(scalar),
        (
            Engine::Alu | Engine::Valu,
            Opcode::Add
            | Opcode::Sub
            | Opcode::Mul
            | Opcode::Div
            | Opcode::Mod
            | Opcode::Cdiv
            | Opcode::And
            | Opcode::Or
            | Opcode::Xor
            | Opcode::Shl
            | Opcode::Shr
            | Opcode::Eq
            | Opcode::Ne
            | Opcode::Lt
            | Opcode::Le
            | Opcode::Gt
            | Opcode::Ge,
        ) => {
            srcs.len() == 2
                && if op.engine == Engine::Alu {
                    scalar_to && srcs.iter().all(scalar)
                } else {
                    vector_to && srcs.iter().all(vector)
                }
        }
        _ => false,
    }
}

fn fma(op: &SsaOp) -> Option<[VReg; 3]> {
    match op.srcs.as_slice() {
        [Operand::VReg(x), Operand::VReg(y), Operand::VReg(z)]
            if op.engine == Engine::Valu && op.opcode == Opcode::MultiplyAdd =>
        {
            Some([*x, *y, *z])
        }
        _ => None,
    }
}

fn op(engine: Engine, opcode: Opcode, dest: VReg, inputs: &[VReg]) -> SsaOp {
    SsaOp::new(
        0,
        engine,
        opcode,
        Some(dest),
        inputs.iter().copied().map(Operand::VReg).collect(),
    )
}

fn unobserved(graph: &SsaGraph, index: usize) -> bool {
    let instruction = &graph.ops[index];
    instruction.trace_id.is_none()
        && instruction.keep_live.as_ref().is_none_or(Vec::is_empty)
        && instruction
            .dest
            .is_some_and(|dest| !graph.is_kept_live(dest) && !graph.is_redefined(dest))
}

fn match_site(
    graph: &SsaGraph,
    values: &ValueFacts,
    paths: &BitPaths,
    live: &[bool],
    address: usize,
    restored_tree: Option<MemLocation>,
) -> Option<Site> {
    let instruction = &graph.ops[address];
    let [path, stride, base] = fma(instruction)?;
    let stride_value = values.value(graph, stride)? as u32;
    // The height-ten two-hop layout keeps explicit address forms at R3.
    // At R14 its identical field ports use the ordinary affine selector,
    // now with an InputStorage footprint spanning both input arrays.
    let terminal_second_visit = instruction.region.and_then(|r| r.round) == Some(14)
        && stride_value == (-(TerminalTwoHop::PITCH as i64)) as u32;
    let dest = instruction.dest.filter(|v| v.is_vector())?;
    let lanes = graph.group_lanes(dest)?;
    let readers = graph.readers(address);
    if !live[address] || lanes.len() != VLEN {
        return None;
    }
    // The rewrite keeps the address VReg and proves its value equal, so readers of the whole
    // vector (e.g. a bilinear record address built on it) may stay; the lanes must be read
    // by exactly the eight packet loads.
    let lane_readers: Vec<usize> = readers.iter().copied()
        .filter(|&r| graph.ops[r].srcs.iter().any(|s| s.as_vreg().is_some_and(|v| lanes.contains(&v))))
        .collect();
    if lane_readers.len() != VLEN {
        return None;
    }
    let mut remaining_lanes = lanes.to_vec();
    for &reader in &lane_readers {
        let reader = &graph.ops[reader];
        let [Operand::VReg(lane)] = reader.srcs.as_slice() else {
            return None;
        };
        if reader.engine != Engine::Load
            || reader.opcode != Opcode::Vload
            || !reader.mem_loc.is_some_and(|mem| {
                (mem.region == MemRegion::Indices || restored_tree == Some(mem)
                    || terminal_second_visit && matches!(mem.region, MemRegion::InputStorage { .. }))
                    && mem.width == VLEN as u32
                    && matches!(mem.offset, MemOffset::Range { .. })
            })
        {
            return None;
        }
        let position = remaining_lanes.iter().position(|v| v == lane)?;
        remaining_lanes.swap_remove(position);
    }

    let base_op = graph.def_index(base)?;
    let broadcast = &graph.ops[base_op];
    let [Operand::VReg(base_scalar)] = broadcast.srcs.as_slice() else {
        return None;
    };
    if broadcast.engine != Engine::Valu
        || broadcast.opcode != Opcode::Vbroadcast
        || !base_scalar.is_scalar()
        || base_op >= address
    {
        return None;
    }
    let BitForm::Pos(bits) = paths.form(graph, values, path)? else {
        return None;
    };
    let [b0, b1, b2] = bits.as_slice() else {
        return None;
    };
    let path_op = graph.def_index(path)?;
    let [prefix, two, last] = fma(&graph.ops[path_op])?;
    let prefix_op = graph.def_index(prefix)?;
    let [first, first_two, middle] = fma(&graph.ops[prefix_op])?;
    let exclusive = |producer, consumer| {
        graph
            .readers(producer)
            .iter()
            .copied()
            .filter(|&i| live[i])
            .eq([consumer])
    };
    if values.value(graph, two) != Some(2)
        || values.value(graph, first_two) != Some(2)
        || [first, middle, last] != [*b0, *b1, *b2]
        || [stride, base].contains(&path)
        || [two, last].contains(&prefix)
        || !exclusive(path_op, address)
        || !exclusive(prefix_op, path_op)
        || ![address, path_op, prefix_op]
            .into_iter()
            .all(|i| unobserved(graph, i))
    {
        return None;
    }
    Some(Site {
        address,
        path: path_op,
        prefix: prefix_op,
        base_op,
        base,
        base_scalar: *base_scalar,
        stride,
        stride_value,
        bits: [*b0, *b1, *b2],
    })
}

/// The four offsets plus the shared delta `d = off1 - off0 = off3 - off2` (2 * stride), with
/// `off1` and `off3` re-expressed as `off0 + d` and `off2 + d`, so the two inner selects are
/// SelectChoices with a precomputed delta (one multiply_add each on the vector ALU).
fn delta_offsets(surgery: &mut Surgery, site: &Site) -> [VReg; 5] {
    let [off0, off1, off2, off3] = offsets(surgery, site);
    let mut stamp = Stamp::of(&surgery.ops()[site.base_op]);
    stamp.symmetry_hint = None;
    let delta = surgery.fresh(true);
    let one = surgery.fresh(true);
    let three = surgery.fresh(true);
    // Before the first site that uses them (after every offset op `offsets` placed).
    surgery.insert_before(site.address, op(Engine::Valu, Opcode::Sub, delta, &[off1, off0]), &stamp);
    surgery.insert_before(site.address, op(Engine::Valu, Opcode::Add, one, &[off0, delta]), &stamp);
    surgery.insert_before(site.address, op(Engine::Valu, Opcode::Add, three, &[off2, delta]), &stamp);
    let _ = off3;
    [off0, one, off2, three, delta]
}

fn offsets(surgery: &mut Surgery, site: &Site) -> [VReg; 4] {
    let mut stamp = Stamp::of(&surgery.ops()[site.base_op]);
    stamp.symmetry_hint = None;
    let mut offsets = [site.base; 4];
    for (coefficient, offset) in offsets.iter_mut().enumerate().skip(1) {
        let word = site.stride_value.wrapping_mul(2 * coefficient as u32);
        let distance = i64::from(word as i32);
        let constant = surgery.constant(distance.abs(), site.base_op, &stamp);
        let opcode = if distance < 0 {
            Opcode::Sub
        } else {
            Opcode::Add
        };
        let scalar = surgery.fresh(false);
        surgery.insert_after(
            site.base_op,
            op(Engine::Alu, opcode, scalar, &[site.base_scalar, constant]),
            &stamp,
        );
        *offset = surgery.broadcast(scalar, site.base_op, &stamp);
    }
    offsets
}

/// Check the straight-line and typed-operand assumptions of ValueFacts and BitPaths.
pub(super) fn check_path_facts(program: &SsaProgram, allow_zero_equality: bool) -> Result<(), String> {
    Surgery::check(program)?;
    // In a graph with control flow, emission order does not prove dominance.
    if let Some(op) = program
        .ops
        .iter()
        .find(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt))
    {
        return Err(format!(
            "op {} requires a control-flow dominance proof",
            op.id
        ));
    }
    if let Some(op) = program
        .ops
        .iter()
        .find(|op| {
            !logical_operands(op) && !(allow_zero_equality && reserved_zero_vector_equality(op, program.zero_vreg))
        })
    {
        return Err(format!(
            "op {} has unsupported logical operand roles",
            op.id
        ));
    }
    if program.zero_vreg.is_some_and(|zero| {
        !zero.is_scalar()
            || program.ops.iter().any(|op| op.dest == Some(zero))
            || program
                .vector_group_lanes
                .values()
                .any(|lanes| lanes.contains(&zero))
    }) {
        return Err("reserved zero must be an unwritten scalar outside vector lanes".into());
    }
    Ok(())
}

pub(crate) fn apply_affine_packet_address(
    program: SsaProgram,
    layout: MemoryLayout,
    limit: Option<usize>,
    select_choices: bool,
    restored_tree: Option<MemLocation>,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport {
        rule: RULE,
        ..Default::default()
    };
    if limit == Some(0) {
        return Ok((program, report));
    }
    if let Err(why) = check_path_facts(&program, false) {
        report.refused = Some(why);
        return Ok((program, report));
    }
    let sites = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let values = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
        let paths = BitPaths::compute(&graph, &values, &layout, &[]);
        let live = graph.live();
        (0..graph.ops.len())
            .filter_map(|i| match_site(&graph, &values, &paths, &live, i, restored_tree))
            .take(limit.unwrap_or(usize::MAX))
            .collect::<Vec<_>>()
    };
    if sites.is_empty() {
        return Ok((program, report));
    }

    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    let mut shared = BTreeMap::new();
    for site in sites {
        let stamp = Stamp::of(&surgery.ops()[site.address]);
        let dest = surgery.ops()[site.address].dest.unwrap();
        let mut select_stamp = stamp.clone();
        select_stamp.symmetry_hint = None;
        let [off0, off1, off2, off3, delta] = *shared
            .entry((site.base_op, site.stride_value))
            .or_insert_with(|| if select_choices {
                delta_offsets(&mut surgery, &site)
            } else {
                let [a, b, c, d] = offsets(&mut surgery, &site);
                [a, b, c, d, a]
            });
        let [b0, b1, b2] = site.bits;
        let low = surgery.fresh(true);
        let high = surgery.fresh(true);
        let prefix = surgery.fresh(true);
        // Inner selects: SelectChoices with the shared delta (flow VSELECT or one
        // multiply_add, the scheduler's pick); the outer one stays a flow VSELECT.
        let shared_delta = |dest, t, f| {
            if !select_choices {
                return op(Engine::Flow, Opcode::Vselect, dest, &[b1, t, f]);
            }
            let mut select = op(Engine::Flow, Opcode::SelectChoice, dest, &[b1, t, f]);
            select.delta_vreg = Some(delta);
            select.needs_subtraction = true;
            select
        };
        let replacement = [
            shared_delta(low, off1, off0),
            shared_delta(high, off3, off2),
            op(Engine::Flow, Opcode::Vselect, prefix, &[b0, high, low]),
            op(
                Engine::Valu,
                Opcode::MultiplyAdd,
                dest,
                &[b2, site.stride, prefix],
            ),
        ];
        let replaced = [site.address, site.path, site.prefix].map(|i| &surgery.ops()[i]);
        if let (Ok(old), Ok(new)) = (counts_of(replaced), counts_of(&replacement)) {
            *report
                .site_classes
                .entry((SITE_KIND, sub(&new, &old)))
                .or_default() += 1;
        }
        for op in replacement {
            let op_stamp = if matches!(op.opcode, Opcode::Vselect | Opcode::SelectChoice) {
                &select_stamp
            } else {
                &stamp
            };
            surgery.insert_before(site.address, op, op_stamp);
        }
        // Surgery removes the newly dead index ops and any dangling old dead users.
        surgery.remove(site.address);
        *report.sites.entry(SITE_KIND).or_default() += 1;
    }
    match surgery.finish_or_refuse()? {
        Finished::Done(program, edits) => {
            report.surgery = edits;
            match (before, dce_counts(&program)) {
                (Ok(before), Ok(after)) => report.close(&before, &after),
                (Err(why), _) | (_, Err(why)) => report.cost_error = Some(why),
            }
            Ok((program, report))
        }
        Finished::Refused(program, why) => {
            report.refused = Some(why);
            Ok((program, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::{CachedSelect, IndexForm, ProblemSpec, SelectBitSource};
    use crate::kernel_builder::transform::tests::{canonical_ops, clone_program, raw_program};

    fn packets() -> SsaProgram {
        raw_program(&ProblemSpec {
            forest_height: 5,
            n_nodes: 63,
            rounds: 5,
            batch_size: 32,
            index_form: IndexForm::Mirrored,
            cached_select: CachedSelect::BitsFlow,
            select_bit_source: SelectBitSource::Path,
            shallow_packet_groups: vec![2],
            values_only: true,
            ..Default::default()
        })
    }

    fn layout() -> MemoryLayout {
        MemoryLayout::problem_with_tree(63, 32)
    }

    fn matched_sites(program: &SsaProgram) -> Vec<Site> {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let values = ValueFacts::compute(&graph, program.zero_vreg, &layout(), &[]);
        let paths = BitPaths::compute(&graph, &values, &layout(), &[]);
        let live = graph.live();
        (0..graph.ops.len())
            .filter_map(|i| match_site(&graph, &values, &paths, &live, i, None))
            .collect()
    }

    fn assert_refused(program: SsaProgram, message: &str) {
        let before = canonical_ops(&program);
        let (after, report) = apply_affine_packet_address(program, layout(), None, false, None).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert!(
            report
                .refused
                .as_deref()
                .is_some_and(|why| why.contains(message)),
            "{report:?}"
        );
        assert_eq!(canonical_ops(&after), before);
    }

    #[test]
    fn refuses_machine_control_flow() {
        let program = packets();
        for (opcode, inputs) in [
            (Opcode::Jump, vec![Operand::Imm(0)]),
            (
                Opcode::CondJump,
                vec![Operand::VReg(program.zero_vreg.unwrap()), Operand::Imm(0)],
            ),
            (Opcode::Halt, Vec::new()),
        ] {
            let mut branched = clone_program(&program);
            branched.ops.push(SsaOp::new(
                branched.ops.len(),
                Engine::Flow,
                opcode,
                None,
                inputs,
            ));
            assert_refused(branched, "dominance");
        }
    }

    #[test]
    fn refuses_physical_scratch_slots_and_wrong_widths() {
        let program = packets();
        let sites = matched_sites(&program);
        assert_eq!(sites.len(), 2);
        let site = &sites[0];
        for (index, position, operand) in [
            (site.base_op, 0, Operand::Imm(0)),
            (site.address, 1, Operand::VReg(site.base_scalar)),
            (site.prefix, 1, Operand::Imm(2)),
        ] {
            let mut malformed = clone_program(&program);
            malformed.ops[index].srcs[position] = operand;
            assert_refused(malformed, "logical operand roles");
        }
    }

    #[test]
    fn refuses_an_assigned_reserved_zero() {
        let mut program = packets();
        let zero = program.zero_vreg.unwrap();
        let mut instruction = op(Engine::Load, Opcode::Const, zero, &[]);
        instruction.srcs = vec![Operand::Imm(7)];
        instruction.produces_constant = Some(7);
        program.ops.insert(0, instruction);
        for (index, op) in program.ops.iter_mut().enumerate() {
            op.id = index;
        }
        assert_refused(program, "reserved zero");
    }

    #[test]
    fn leaves_traced_sites_and_other_memory_reads_alone() {
        let program = packets();
        let sites = matched_sites(&program);
        assert_eq!(sites.len(), 2);
        let mut edited = clone_program(&program);
        edited.ops[sites[0].path].trace_id = Some("path".into());
        let load = {
            let graph = SsaGraph::new(&edited.ops, &edited.vector_group_lanes);
            graph.readers(sites[1].address)[0]
        };
        edited.ops[load].mem_loc.as_mut().unwrap().region = MemRegion::Tree;
        let before = canonical_ops(&edited);
        let (after, report) = apply_affine_packet_address(edited, layout(), None, false, None).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert!(report.refused.is_none(), "{report:?}");
        assert_eq!(canonical_ops(&after), before);
    }
}
