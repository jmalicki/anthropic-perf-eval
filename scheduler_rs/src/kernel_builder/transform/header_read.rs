//! Read the header with one vector load from the zero word, and drop `p + 0` address copies.
//!
//! Two site classes (docs/research/endpoint-fill.md, sections 2 and 3):
//!
//! * `header-vload`: the scalar header loads (`load mem[k]`, `k` a constant header word) become
//!   one `vload` of words 0..7 whose address is the zero register, so the pointers are ready one
//!   cycle after entry instead of after a constant and a dependent load. Words 0..7 are in bounds
//!   on both supported layouts (seven-word frozen: word 7 is tree word 0; eight-word local: the
//!   extra-room pointer), and words 4, 5, 6 are the same fields on both. Lanes no one reads are
//!   discarded. Only loads before the first memory write qualify (no store can have changed
//!   the header).
//!
//!   Scratch: a decomposed vector stays live, all eight words, until its last lane read. A
//!   pointer that is still read near the scratch peak (the value pointer is read by the final
//!   store addresses, until cycle 736 of the 895, past its 1,533-word peak near cycle 640)
//!   would hold eight words there instead of one. So readers that only feed store addresses
//!   keep a scalar load of the same header word (a re-load, not a copy of the lane): it has
//!   no dependency on the vector, so the vector dies with the start-up readers whatever the
//!   scheduler does with the late ones. It costs one LOAD slot per such pointer and no word
//!   at the peak. A one-lane copy would instead keep the vector live until the copy issues,
//!   which nothing forces to be early. The opt-in index lane policy lets index store
//!   addresses use the original vector lane, trading scratch liveness for one LOAD.
//! * `zero-offset-address`: `d = p + z` with `z` the zero register (or a known 0), read only
//!   as the address operand of loads and stores and not a lane of a vector group, is removed
//!   and its readers read `p` (`x + 0 = x` mod 2^32). Lanes of an assembled address vector
//!   must stay where they are and are not touched.

use std::collections::{BTreeSet, HashSet};

use crate::kernel_builder::SsaProgram;
use crate::types::{ConstEncoding, Engine, MemLocation, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::valid_operand_kinds;
use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{safe_literals, shadowed_named_suppliers, MemoryLayout, ValueFacts};

/// Header words a vector read from address 0 covers.
const HEADER_SPAN: i64 = VLEN as i64;

/// Whether op `i` reads `v` only as a memory address (operand 0 of a load or a store).
fn address_only(op: &SsaOp, v: VReg) -> bool {
    let reads: Vec<usize> =
        op.srcs.iter().enumerate().filter(|(_, s)| s.as_vreg() == Some(v)).map(|(k, _)| k).collect();
    !reads.is_empty()
        && reads == [0]
        && matches!(
            (op.engine, op.opcode),
            (Engine::Load, Opcode::Load | Opcode::Vload) | (Engine::Store, Opcode::Store | Opcode::Vstore)
        )
        && op.keep_live.as_ref().map_or(true, |k| !k.contains(&v))
}

/// Per op: its result is read only to form store addresses (directly, or through scalar adds
/// that are themselves store-address-only).
fn store_address_only(program: &SsaProgram, graph: &SsaGraph) -> Vec<bool> {
    let n = program.ops.len();
    let mut only = vec![false; n];
    for i in (0..n).rev() {
        let op = &program.ops[i];
        let Some(dest) = op.dest.filter(|d| d.is_scalar()) else { continue };
        if graph.is_kept_live(dest) {
            continue;
        }
        let readers = graph.readers(i);
        only[i] = !readers.is_empty()
            && readers.iter().all(|&r| {
                let user = &program.ops[r];
                (user.engine == Engine::Store && address_only(user, dest))
                    || (user.engine == Engine::Alu && user.opcode == Opcode::Add && only[r] && user.keep_live.is_none())
            });
    }
    only
}

struct HeaderLoad {
    index: usize,
    word: i64,
    dest: VReg,
    late_readers: Vec<usize>,
    early: bool,
}

fn header_loads(program: &SsaProgram, graph: &SsaGraph, facts: &ValueFacts) -> Vec<HeaderLoad> {
    let grouped: BTreeSet<VReg> = program.vector_group_lanes.values().flatten().copied().collect();
    let late = store_address_only(program, graph);
    let live = graph.live();
    let mut out = Vec::new();
    for (index, op) in program.ops.iter().enumerate() {
        if op.writes_memory() || matches!(op.opcode, Opcode::Barrier | Opcode::Halt | Opcode::Jump | Opcode::CondJump) {
            break; // a store may have rewritten the header
        }
        if !live[index]
            || op.engine != Engine::Load
            || op.opcode != Opcode::Load
            || op.keep_live.is_some()
            || op.trace_id.is_some()
        {
            continue;
        }
        let Some(dest) = op.dest.filter(|d| d.is_scalar() && !grouped.contains(d)) else { continue };
        let Some(Operand::VReg(address)) = op.srcs.first() else { continue };
        let Some(word) = facts.value(graph, *address) else { continue };
        if !(0..HEADER_SPAN).contains(&word) || op.mem_loc != Some(MemLocation::word(MemRegion::Header, word)) {
            continue;
        }
        let readers = graph.readers(index);
        let late_readers: Vec<usize> = readers
            .iter()
            .copied()
            .filter(|&r| {
                late[r] || {
                    let u = &program.ops[r];
                    u.engine == Engine::Store && address_only(u, dest)
                }
            })
            .collect();
        let early = readers.len() > late_readers.len();
        out.push(HeaderLoad { index, word, dest, late_readers, early });
    }
    out
}

/// Clone op `at` with every read of `old` replaced by `new`, in place of the original.
fn reroute(surgery: &mut Surgery, at: usize, old: VReg, new: VReg) {
    let mut op = surgery.ops()[at].clone();
    for s in op.srcs.iter_mut() {
        if s.as_vreg() == Some(old) {
            *s = Operand::VReg(new);
        }
    }
    let stamp = Stamp::of(&op);
    surgery.insert_before(at, op, &stamp);
    surgery.remove(at);
}

fn zero_offset_sites(program: &SsaProgram, graph: &SsaGraph, facts: &ValueFacts) -> Vec<(usize, VReg)> {
    let grouped: BTreeSet<VReg> = program.vector_group_lanes.values().flatten().copied().collect();
    let mut sites = Vec::new();
    for (index, op) in program.ops.iter().enumerate() {
        if op.engine != Engine::Alu
            || op.opcode != Opcode::Add
            || op.srcs.len() != 2
            || op.keep_live.is_some()
            || op.trace_id.is_some()
        {
            continue;
        }
        let Some(dest) = op.dest.filter(|d| d.is_scalar() && !grouped.contains(d) && !graph.is_kept_live(*d)) else {
            continue;
        };
        let (Some(a), Some(b)) = (op.srcs[0].as_vreg(), op.srcs[1].as_vreg()) else { continue };
        let base = match (facts.value(graph, a), facts.value(graph, b)) {
            (_, Some(0)) => a,
            (Some(0), _) => b,
            _ => continue,
        };
        let readers = graph.readers(index);
        if !readers.is_empty() && readers.iter().all(|&r| address_only(&program.ops[r], dest)) {
            sites.push((index, base));
        }
    }
    sites
}

pub(crate) fn apply_header_read(program: SsaProgram, layout: MemoryLayout) -> Result<(SsaProgram, RuleReport), String> {
    apply_header_read_with_index_lane(program, layout, false)
}

pub(crate) fn apply_header_read_with_index_lane(
    program: SsaProgram,
    layout: MemoryLayout,
    retain_index_header_lane: bool,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "header-read", ..Default::default() };
    if program.ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump)) {
        report.refused = Some("control flow requires a dominance proof".into());
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    let Some(zero) = program.zero_vreg else {
        report.refused = Some("no reserved zero register to address word 0 with".into());
        return Ok((program, report));
    };
    let (loads, copies, named_suppliers) = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
        let mut loads: Vec<HeaderLoad> =
            header_loads(&program, &graph, &facts).into_iter().filter(|h| h.early).collect();
        let mut copies = zero_offset_sites(&program, &graph, &facts);
        let mut named_suppliers = HashSet::new();
        if retain_index_header_lane {
            let valid_zero = zero.is_scalar()
                && graph.def_index(zero).is_none()
                && graph.element_of(zero).is_none()
                && graph.group_lanes(zero).is_none();
            if !valid_zero
                || program.ops.iter().any(|op| !op.vselect_only_deps.is_empty() || !op.fma_only_deps.is_empty())
            {
                report.refused = Some(
                    "retaining the Indices lane requires an immutable zero and no conditional dependencies".into(),
                );
                return Ok((program, report));
            }
            let (words, named) = safe_literals(&graph, true, &HashSet::new());
            named_suppliers = shadowed_named_suppliers(&program.ops, &named);
            let literal = |src: &Operand| {
                let v = src.as_vreg().filter(|v| v.is_scalar())?;
                if v == zero {
                    Some(0)
                } else {
                    words.get(&v).copied()
                }
            };
            loads.retain(|h| {
                let op = &program.ops[h.index];
                !has_live_metadata(op)
                    && op.produces_constant.is_none()
                    && matches!(op.srcs.as_slice(), [src] if literal(src) == Some(h.word as u32))
                    && !graph.is_kept_live(h.dest)
                    && graph.readers(h.index).iter().all(|&i| valid_scalar_reader(&program.ops[i], h.dest))
            });
            copies.retain(|&(index, base)| {
                let op = &program.ops[index];
                !has_live_metadata(op)
                    && op.produces_constant.is_none()
                    && base.is_scalar()
                    && op.srcs.iter().any(|src| src.as_vreg() != Some(base) && literal(src) == Some(0))
            });
        }
        (loads, copies, named_suppliers)
    };
    if loads.is_empty() && copies.is_empty() {
        return Ok((program, report));
    }
    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;

    let copy_base: std::collections::BTreeMap<usize, VReg> = copies.iter().copied().collect();
    // Ops already replaced this pass (a rerouted clone or a removed copy).
    let mut handled: BTreeSet<usize> = BTreeSet::new();
    let mut lane_of: std::collections::BTreeMap<VReg, VReg> = std::collections::BTreeMap::new();

    if let Some(first) = loads.first() {
        let anchor = &surgery.ops()[first.index];
        let stamp = Stamp::of(anchor);
        let (vector, lanes) = surgery.fresh_decomposed_vector();
        let mut vload = SsaOp::new(0, Engine::Load, Opcode::Vload, Some(vector), vec![Operand::VReg(zero)]);
        vload.mem_loc = Some(MemLocation::block(MemRegion::Header, 0, VLEN as u32));
        let removed = counts_of(loads.iter().map(|h| &surgery.ops()[h.index]))?;
        let delta = sub(&counts_of([&vload])?, &removed);
        *report.site_classes.entry(("header-vload", delta)).or_default() += 1;
        surgery.insert_before(first.index, vload, &stamp);
        for h in &loads {
            let retain_lane = retain_index_header_lane && h.word == layout.indices_word && h.word < 7;
            if !h.late_readers.is_empty() && retain_lane {
                *report.sites.entry("retained-index-header-lane").or_default() += 1;
            } else if !h.late_readers.is_empty() {
                // Re-load the word for the store-address readers (see the module doc).
                let mut reload = surgery.ops()[h.index].clone();
                let late = surgery.fresh(false);
                reload.dest = Some(late);
                let stamp = Stamp::of(&reload);
                surgery.insert_before(h.index, reload, &stamp);
                for &r in &h.late_readers {
                    if copy_base.contains_key(&r) {
                        // `late + 0`: its readers (store addresses) read `late` directly.
                        let dest = surgery.ops()[r].dest.expect("matched add has a result");
                        let readers: Vec<usize> = surgery
                            .ops()
                            .iter()
                            .enumerate()
                            .filter(|(_, op)| op.srcs.iter().any(|s| s.as_vreg() == Some(dest)))
                            .map(|(i, _)| i)
                            .collect();
                        for u in readers {
                            reroute(&mut surgery, u, dest, late);
                            handled.insert(u);
                        }
                        surgery.remove(r);
                    } else {
                        reroute(&mut surgery, r, h.dest, late);
                    }
                    handled.insert(r);
                }
            }
            surgery.remove(h.index);
            surgery.replace_uses(h.dest, lanes[h.word as usize]);
            lane_of.insert(h.dest, lanes[h.word as usize]);
        }
        report.sites.insert("header-vload", 1);
    }
    let mut n_copies = 0;
    for &(index, base) in &copies {
        if handled.contains(&index) {
            continue;
        }
        let dest = surgery.ops()[index].dest.expect("matched add has a result");
        let removed = counts_of([&surgery.ops()[index]])?;
        *report.site_classes.entry(("zero-offset-address", sub(&Default::default(), &removed))).or_default() += 1;
        surgery.remove(index);
        // A base that was a header load is now its lane: rename to the final name directly.
        surgery.replace_uses(dest, *lane_of.get(&base).unwrap_or(&base));
        n_copies += 1;
    }
    if n_copies > 0 {
        report.sites.insert("zero-offset-address", n_copies);
    }

    match surgery.finish_protecting(|op| named_suppliers.contains(&op.id))? {
        Finished::Refused(p, why) => {
            report.refused = Some(why);
            report.site_classes.clear();
            report.sites.clear();
            Ok((p, report))
        }
        Finished::Done(p, edits) => {
            report.surgery = edits;
            report.add_facts(&[layout.fact()]);
            match before.and_then(|before| Ok((before, dce_counts(&p)?))) {
                Ok((before, after)) => report.close(&before, &after),
                Err(e) => report.cost_error = Some(e),
            }
            Ok((p, report))
        }
    }
}

/// Metadata that can keep an operation observable or constrain its issue time.
fn has_live_metadata(op: &SsaOp) -> bool {
    op.live_out
        || op.keep_live.is_some()
        || op.trace_id.is_some()
        || op.delta_vreg.is_some()
        || op.sub_temp_vreg.is_some()
        || op.earliest_issue.is_some()
        || op.select_choice_parent.is_some()
        || !op.vselect_only_deps.is_empty()
        || !op.fma_only_deps.is_empty()
}

/// Prove a header address from the reserved zero or an explicit scalar literal.
fn entry_header_word(graph: &SsaGraph, operand: &Operand, zero: Option<VReg>) -> Option<i64> {
    let register = match operand {
        Operand::Imm(0) if zero.is_some() => return Some(0),
        Operand::VReg(register) if register.is_scalar() => *register,
        _ => return None,
    };
    if Some(register) == zero {
        return Some(0);
    }

    let producer = &graph.ops[graph.def_index(register)?];
    if has_live_metadata(producer) {
        return None;
    }
    let [Operand::Imm(word)] = producer.srcs.as_slice() else { return None };
    let literal = match (producer.engine, producer.opcode, &producer.const_alternatives) {
        (Engine::Load, Opcode::Const, None) => producer.produces_constant.is_none_or(|value| value == *word),
        (Engine::Load, Opcode::ConstChoice, Some(encodings)) => {
            producer.produces_constant == Some(*word)
                && !encodings.is_empty()
                && encodings.iter().all(|encoding| match encoding {
                    ConstEncoding::Load => true,
                    ConstEncoding::AddImm { value } => zero.is_some() && value == word,
                    _ => false,
                })
        }
        _ => false,
    };
    literal.then_some(*word)
}

/// Both the old scalar and the forwarded lane must be read as one scratch word.
fn valid_scalar_reader(op: &SsaOp, value: VReg) -> bool {
    op.delta_vreg != Some(value)
        && valid_operand_kinds(op)
        && matches!(
            (op.engine, op.opcode),
            (Engine::Alu, _)
                | (Engine::Valu, Opcode::Vbroadcast)
                | (Engine::Flow, Opcode::AddImm | Opcode::Select)
                | (Engine::Load, Opcode::Load | Opcode::Vload)
                | (Engine::Store, Opcode::Store | Opcode::Vstore)
        )
}

/// Reuse a lane of an earlier, already live header VLOAD for a scalar load of the same
/// entry version. Opt in separately from header-read: referring to the lane can extend
/// the lifetime of the entire vector.
pub(crate) fn apply_header_load_forward(
    program: SsaProgram,
    layout: MemoryLayout,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "header-load-forward", ..Default::default() };
    if program.ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump)) {
        report.refused = Some("control flow requires a dominance proof".into());
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }

    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let grouped: BTreeSet<_> = program.vector_group_lanes.values().flatten().copied().collect();
    let zero = program.zero_vreg;
    if zero.is_some_and(|reg| {
        !reg.is_scalar()
            || graph.def_index(reg).is_some()
            || grouped.contains(&reg)
            || program.vector_group_lanes.contains_key(&reg)
    }) {
        report.refused = Some("reserved zero must be an unwritten scalar outside vector groups".into());
        return Ok((program, report));
    }
    let live = graph.live();
    let header = MemLocation::block(MemRegion::Header, 0, VLEN as u32);
    // Word 7 is part of the tree in the frozen ABI.
    const COMMON_HEADER_WORDS: i64 = 7;
    let mut source = None;
    let mut sites = Vec::new();
    for (i, op) in program.ops.iter().enumerate() {
        if op.writes_memory() || matches!(op.opcode, Opcode::Barrier | Opcode::Pause | Opcode::Halt) {
            break;
        }
        if !live[i] || op.engine != Engine::Load {
            continue;
        }
        let [address] = op.srcs.as_slice() else { continue };
        let (Some(dest), Some(word)) = (op.dest, entry_header_word(&graph, address, zero)) else { continue };
        if op.opcode == Opcode::Vload && dest.is_vector() && word == 0 && op.mem_loc == Some(header) {
            if let Some(lanes) =
                graph.group_lanes(dest).filter(|lanes| lanes.len() == VLEN && lanes.iter().all(|lane| lane.is_scalar()))
            {
                source = Some((dest, lanes));
            }
        }
        if op.opcode != Opcode::Load
            || !dest.is_scalar()
            || grouped.contains(&dest)
            || has_live_metadata(op)
            || op.produces_constant.is_some()
            || !(0..COMMON_HEADER_WORDS).contains(&word)
            || op.mem_loc != Some(MemLocation::word(MemRegion::Header, word))
            || graph.is_kept_live(dest)
            || graph.readers(i).iter().any(|&reader| !valid_scalar_reader(&program.ops[reader], dest))
        {
            continue;
        }
        if let Some((vector, lanes)) = source {
            let lane = word as usize;
            if let Some(&value) = lanes.get(lane) {
                if graph.element_of(value) == Some((vector, lane)) && graph.def_index(value).is_none() {
                    sites.push((i, dest, value));
                }
            }
        }
    }
    if sites.is_empty() {
        return Ok((program, report));
    }

    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    for &(index, dest, lane) in &sites {
        let delta = sub(&Default::default(), &counts_of([&surgery.ops()[index]])?);
        *report.site_classes.entry(("reload", delta)).or_default() += 1;
        surgery.remove(index);
        surgery.replace_uses(dest, lane);
    }
    match surgery.finish_or_refuse()? {
        Finished::Refused(p, why) => {
            report.refused = Some(why);
            report.site_classes.clear();
            Ok((p, report))
        }
        Finished::Done(p, edits) => {
            report.surgery = edits;
            report.sites.insert("reload", sites.len());
            report.add_facts(&[layout.fact()]);
            match before.and_then(|before| Ok((before, dce_counts(&p)?))) {
                Ok((before, after)) => report.close(&before, &after),
                Err(e) => report.cost_error = Some(e),
            }
            Ok((p, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::TransformKind;
    use crate::kernel_builder::pipeline::passes::transform::apply_transform;
    use crate::kernel_builder::transform::{interp, tests::clone_program};
    use crate::kernel_builder::SsaEmitContext;

    /// Start-up as the emitter writes it: three header pointers by scalar loads, a value load
    /// at `values + 0`, a tree load at `forest + 0`, an index load, and final stores at
    /// `values + 8 g` that are the value pointer's only late readers.
    fn fixture(store_indices: bool) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let pointer = |emit: &mut SsaEmitContext, word: i64| {
            let address = emit.emit_const_choice(word);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
            emit.emit_load(address)
        };
        let forest = pointer(&mut emit, 4);
        let indices = pointer(&mut emit, 5);
        let values = pointer(&mut emit, 6);
        let v_addr = emit.emit_alu(Opcode::Add, values, zero);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        let v = emit.emit_vload(v_addr);
        let t_addr = emit.emit_alu(Opcode::Add, forest, zero);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, 0, VLEN as u32));
        let t = emit.emit_vload(t_addr);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
        let i = emit.emit_vload(indices);
        let x = emit.emit_valu(Opcode::Xor, v, t);
        let y = emit.emit_valu(Opcode::Add, x, i);
        for g in 0..2i64 {
            let off = emit.emit_const_choice(8 * g);
            let s_addr = emit.emit_alu(Opcode::Add, values, off);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8 * g, VLEN as u32));
            emit.emit_vstore(s_addr, if g == 0 { y } else { x });
        }
        if store_indices {
            let s_addr = emit.emit_alu(Opcode::Add, indices, zero);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
            emit.emit_vstore(s_addr, x);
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

    fn rewrite(program: SsaProgram) -> (SsaProgram, usize) {
        let kind = TransformKind::from_str("header-read").unwrap();
        let (program, outcome) = apply_transform(program, kind, Some(16)).unwrap();
        (program, outcome.sites)
    }

    fn count(p: &SsaProgram, opcode: Opcode) -> usize {
        p.ops.iter().filter(|op| op.opcode == opcode).count()
    }

    fn forward_fixture(between: impl FnOnce(&mut SsaEmitContext, VReg)) -> (SsaProgram, VReg, VReg) {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let word = emit.emit_const_choice(5);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, VLEN as u32));
        let vector = emit.emit_vload(zero);
        let lanes = emit.decompose_vector(vector);
        between(&mut emit, word);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 5));
        let reload = emit.emit_load(word);
        let input_address = emit.emit_alu(Opcode::Add, lanes[6], zero);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        let input = emit.emit_vload(input_address);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
        emit.emit_vstore(reload, input);
        (
            SsaProgram {
                ops: emit.ops,
                vreg_def: emit.vreg_def,
                vreg_count: emit.next_vreg_id,
                const_alternatives: emit.const_alternatives,
                zero_vreg: emit.zero_vreg,
                vector_group_lanes: emit.vector_group_lanes,
            },
            vector,
            lanes[5],
        )
    }

    fn forward(program: SsaProgram) -> (SsaProgram, usize) {
        let rule = TransformKind::from_str("header-load-forward").unwrap();
        let (program, outcome) = apply_transform(program, rule, Some(8)).unwrap();
        (program, outcome.sites)
    }

    #[test]
    fn forwards_live_vector_lane_without_copy_on_both_layouts() {
        let (before, vector, lane) = forward_fixture(|_, _| {});
        let (after, sites) = forward(clone_program(&before));
        assert_eq!(sites, 1);
        assert_eq!(count(&before, Opcode::Load), 1);
        assert_eq!(count(&after, Opcode::Load), 0);
        assert_eq!(count(&before, Opcode::Vload), count(&after, Opcode::Vload));
        assert_eq!(after.vector_group_lanes[&vector][5], lane);
        assert_eq!(after.ops.last().unwrap().srcs[0], Operand::VReg(lane));
        for header in [7usize, 8] {
            let mut actual: Vec<u32> = (0..header + 17).map(|i| 1000 + i as u32).collect();
            actual[4] = header as u32;
            actual[5] = actual[4] + 1;
            actual[6] = actual[5] + 8;
            let mut expected = actual.clone();
            interp::run(&before, &mut expected).unwrap();
            interp::run(&after, &mut actual).unwrap();
            assert_eq!(actual, expected);
        }
        assert_eq!(forward(after).1, 0);
    }

    #[test]
    fn forwarding_stops_at_writes_and_observation_boundaries() {
        assert_eq!(
            forward(
                forward_fixture(|emit, addr| {
                    let other = emit.emit_const_choice(42);
                    emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 5));
                    emit.emit_store(addr, other);
                })
                .0
            )
            .1,
            0
        );
        assert_eq!(forward(forward_fixture(|emit, _| emit.emit_pause()).0).1, 0);
        assert_eq!(forward(forward_fixture(|emit, _| emit.emit_barrier()).0).1, 0);
    }

    #[test]
    fn ignores_annotation_without_matching_address_and_excludes_word_seven() {
        let (mut wrong_address, _, _) = forward_fixture(|_, _| {});
        let reload = wrong_address.ops.iter_mut().find(|op| op.opcode == Opcode::Load).unwrap();
        reload.srcs = vec![Operand::Imm(5)];
        assert_eq!(forward(wrong_address).1, 0);

        let (mut outside_prefix, _, _) = forward_fixture(|_, _| {});
        let constant = outside_prefix.ops.iter_mut().find(|op| op.opcode == Opcode::ConstChoice).unwrap();
        constant.srcs = vec![Operand::Imm(7)];
        constant.produces_constant = Some(7);
        constant.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: 7 }]);
        let reload = outside_prefix.ops.iter_mut().find(|op| op.opcode == Opcode::Load).unwrap();
        reload.mem_loc = Some(MemLocation::word(MemRegion::Header, 7));
        assert_eq!(forward(outside_prefix).1, 0);
    }

    #[test]
    fn refuses_defined_or_grouped_reserved_zero() {
        let (mut defined, _, _) = forward_fixture(|_, _| {});
        let zero = defined.zero_vreg.unwrap();
        defined.ops.insert(0, SsaOp::new(0, Engine::Load, Opcode::Const, Some(zero), vec![Operand::Imm(1)]));
        assert_eq!(forward(defined).1, 0);

        let (mut grouped, vector, _) = forward_fixture(|_, _| {});
        let zero = grouped.zero_vreg.unwrap();
        grouped.vector_group_lanes.get_mut(&vector).unwrap()[0] = zero;
        assert_eq!(forward(grouped).1, 0);
    }

    #[test]
    fn refuses_wrong_literal_alternatives_and_live_out_loads() {
        let (mut alternative, _, _) = forward_fixture(|_, _| {});
        let literal = alternative.ops.iter_mut().find(|op| op.opcode == Opcode::ConstChoice).unwrap();
        literal.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: 6 }]);
        assert_eq!(forward(alternative).1, 0);

        let (mut nominal, _, _) = forward_fixture(|_, _| {});
        let literal = nominal.ops.iter_mut().find(|op| op.opcode == Opcode::ConstChoice).unwrap();
        literal.produces_constant = Some(6);
        literal.const_alternatives = Some(vec![ConstEncoding::Load]);
        assert_eq!(forward(nominal).1, 0);

        let (mut live_out, _, _) = forward_fixture(|_, _| {});
        let reload = live_out.ops.iter_mut().find(|op| op.opcode == Opcode::Load).unwrap();
        reload.live_out = true;
        assert_eq!(forward(live_out).1, 0);
    }

    #[test]
    fn does_not_remove_a_faulting_address_cone_that_folds_to_zero() {
        let mut computed = None;
        let (mut program, _, _) = forward_fixture(|emit, _| {
            let zero = emit.zero_vreg.unwrap();
            let pointer = emit.emit_const_choice(1024);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, 0));
            let possibly_faulting = emit.emit_load(pointer);
            computed = Some(emit.emit_alu(Opcode::Mul, zero, possibly_faulting));
        });
        let reload =
            program.ops.iter_mut().find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Header, 5))).unwrap();
        reload.mem_loc = Some(MemLocation::word(MemRegion::Header, 0));
        reload.srcs = vec![Operand::VReg(computed.unwrap())];
        let n_ops = program.ops.len();
        let (after, sites) = forward(program);
        assert_eq!(sites, 0);
        assert_eq!(after.ops.len(), n_ops);
        assert_eq!(count(&after, Opcode::Load), 2);
    }

    #[test]
    fn does_not_remove_a_literal_with_a_kept_live_input() {
        let mut address = None;
        let (mut program, _, _) = forward_fixture(|emit, _| {
            let pointer = emit.emit_const_choice(1024);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, 0));
            let possibly_faulting = emit.emit_load(pointer);
            address = Some(emit.emit_const_choice(4));
            emit.ops.last_mut().unwrap().keep_live = Some(vec![possibly_faulting]);
        });
        let reload =
            program.ops.iter_mut().find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Header, 5))).unwrap();
        reload.mem_loc = Some(MemLocation::word(MemRegion::Header, 4));
        reload.srcs = vec![Operand::VReg(address.unwrap())];
        assert_eq!(forward(program).1, 0);
    }

    #[test]
    fn preserves_earliest_issue_for_reload_and_address_producer() {
        for opcode in [Opcode::Load, Opcode::ConstChoice] {
            let (mut program, _, _) = forward_fixture(|_, _| {});
            let op = program.ops.iter_mut().find(|op| op.opcode == opcode).unwrap();
            op.earliest_issue = Some(10);
            assert_eq!(forward(program).1, 0);
        }
    }

    #[test]
    fn refuses_a_scalar_reload_used_as_a_raw_vector_operand() {
        let (mut program, _, _) = forward_fixture(|_, _| {});
        let reload = program.ops.iter().find(|op| op.opcode == Opcode::Load).unwrap().dest.unwrap();
        let mut bad_store = program.ops.last().unwrap().clone();
        bad_store.id = program.ops.len();
        bad_store.srcs[1] = Operand::VReg(reload);
        program.ops.push(bad_store);
        assert_eq!(forward(program).1, 0);
    }

    #[test]
    fn store_only_reload_remains_available_under_scratch_pressure() {
        use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};

        let (program, _, _) = forward_fixture(|_, _| {});
        let mut config = PipelineConfig::default();
        config.compiler.transform_batch_size = Some(8);
        config.compiler.scratch_size = 16;
        config.scratch_budget = 16;
        let mut original = PipelineContext::new(clone_program(&program), config.clone());
        original.run_greedy_pipeline(true).unwrap();
        assert!(!original.address_result.as_ref().unwrap().budget_exceeded);

        config.compiler.transforms = vec![TransformKind::HeaderLoadForward];
        let mut constrained = PipelineContext::new(clone_program(&program), config.clone());
        constrained.run_greedy_pipeline(true).unwrap();
        let allocation = constrained.address_result.as_ref().unwrap();
        assert_eq!(allocation.peak_live, 17);
        assert!(allocation.budget_exceeded);

        config.compiler.scratch_size = 32;
        config.scratch_budget = 32;
        let mut forwarded = PipelineContext::new(program, config);
        forwarded.run_greedy_pipeline(true).unwrap();
        assert_eq!(forwarded.transform_sites, vec![("header-load-forward".into(), 1)]);
        assert!(forwarded.lowered_ops.is_some());
        assert!(!forwarded.address_result.as_ref().unwrap().budget_exceeded);
    }

    #[test]
    fn one_header_vload_keeps_a_reload_for_store_addresses_and_drops_zero_offsets() {
        let before = fixture(false);
        let (after, sites) = rewrite(clone_program(&before));
        assert!(sites >= 2, "header vload and at least one zero-offset address");
        // Three scalar header loads -> one vload plus one re-load of the value pointer for the
        // store addresses.
        assert_eq!(count(&before, Opcode::Load), 3);
        assert_eq!(count(&after, Opcode::Load), 1);
        assert_eq!(count(&after, Opcode::Vload), count(&before, Opcode::Vload) + 1);
        let header = after
            .ops
            .iter()
            .find(|op| op.mem_loc == Some(MemLocation::block(MemRegion::Header, 0, VLEN as u32)))
            .unwrap();
        assert_eq!(header.srcs, vec![Operand::VReg(after.zero_vreg.unwrap())]);
        // The vload addresses of values and tree read the pointers directly.
        let adds_of_zero = after
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::Add && op.srcs.iter().any(|s| s.as_vreg() == after.zero_vreg))
            .count();
        assert_eq!(adds_of_zero, 0);
        Surgery::check(&after).unwrap();
        // Same memory on both header layouts.
        for header in [7usize, 8] {
            let mut actual: Vec<u32> = (0..header + 64).map(|i| 1000 + i as u32).collect();
            actual[4] = header as u32;
            actual[5] = actual[4] + 16;
            actual[6] = actual[5] + 16;
            let mut expected = actual.clone();
            interp::run(&before, &mut expected).unwrap();
            interp::run(&after, &mut actual).unwrap();
            assert_eq!(actual, expected);
        }
        // Idempotent.
        assert_eq!(rewrite(clone_program(&after)).1, 0);
    }

    #[test]
    fn retains_the_index_lane_without_retaining_the_values_lane() {
        let before = fixture(true);
        let (control, _) = rewrite(clone_program(&before));
        let (after, report) =
            apply_header_read_with_index_lane(clone_program(&before), MemoryLayout::problem(16), true).unwrap();
        assert_eq!(report.sites["retained-index-header-lane"], 1);
        assert_eq!(count(&control, Opcode::Load), 2);
        let reloads: Vec<_> = after.ops.iter().filter(|op| op.opcode == Opcode::Load).map(|op| op.mem_loc).collect();
        assert_eq!(reloads, [Some(MemLocation::word(MemRegion::Header, 6))]);
        for header in [7usize, 8] {
            let mut actual: Vec<u32> = (0..header + 64).map(|i| 1000 + i as u32).collect();
            actual[4] = header as u32;
            actual[5] = actual[4] + 16;
            actual[6] = actual[5] + 16;
            let mut expected = actual.clone();
            interp::run(&before, &mut expected).unwrap();
            interp::run(&after, &mut actual).unwrap();
            assert_eq!(actual, expected);
        }
    }

    #[test]
    fn retaining_the_index_lane_requires_the_actual_header_word() {
        let mut before = fixture(true);
        let literal = before.ops.iter_mut().find(|op| op.produces_constant == Some(5)).unwrap();
        literal.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: 6 }]);
        let (after, report) = apply_header_read_with_index_lane(before, MemoryLayout::problem(16), true).unwrap();
        assert!(!report.sites.contains_key("retained-index-header-lane"));
        assert!(after
            .ops
            .iter()
            .any(|op| { op.opcode == Opcode::Load && op.mem_loc == Some(MemLocation::word(MemRegion::Header, 5)) }));
    }

    #[test]
    fn a_store_before_the_header_loads_stops_the_header_site() {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let one = emit.emit_const_choice(1);
        let address = emit.emit_const_choice(6);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        emit.emit_store(address, one);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let values = emit.emit_load(address);
        let v_addr = emit.emit_alu(Opcode::Add, values, zero);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        let v = emit.emit_vload(v_addr);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        emit.emit_vstore(values, v);
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let (after, _) = rewrite(clone_program(&program));
        assert_eq!(count(&after, Opcode::Load), 1, "the header load after a store stays");
    }
}
