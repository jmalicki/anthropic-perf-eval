//! Select a shared prefix offset for a three-bit packet address.
//!
//! The address `base + stride * (4*b0 + 2*b1 + b2)` keeps its last
//! multiply-add. Three flow selects replace two exclusive vector index
//! updates. Bias offsets are shared across sites with the same base and stride.
//! Arithmetic is modulo 2^32. Each load retains its original address VReg,
//! memory range and access order.

use std::collections::BTreeMap;

use crate::types::{Engine, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::super::SsaProgram;
use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::select_bits::{BitForm, BitPaths};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{MemoryLayout, ValueFacts};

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
) -> Option<Site> {
    let instruction = &graph.ops[address];
    let [path, stride, base] = fma(instruction)?;
    let dest = instruction.dest.filter(|v| v.is_vector())?;
    let lanes = graph.group_lanes(dest)?;
    let readers = graph.readers(address);
    if !live[address] || readers.len() != VLEN || lanes.len() != VLEN {
        return None;
    }
    let mut remaining_lanes = lanes.to_vec();
    for &reader in readers {
        let reader = &graph.ops[reader];
        let [Operand::VReg(lane)] = reader.srcs.as_slice() else {
            return None;
        };
        if reader.engine != Engine::Load
            || reader.opcode != Opcode::Vload
            || !reader.mem_loc.is_some_and(|mem| {
                mem.region == MemRegion::Indices
                    && mem.width == VLEN as u32
                    && matches!(mem.offset, MemOffset::Range { .. })
            })
        {
            return None;
        }
        let position = remaining_lanes.iter().position(|v| v == lane)?;
        remaining_lanes.swap_remove(position);
    }

    let stride_value = values.value(graph, stride)? as u32;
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

fn offsets(surgery: &mut Surgery, site: &Site) -> [VReg; 4] {
    let stamp = Stamp::of(&surgery.ops()[site.base_op]);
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

pub(crate) fn apply_affine_packet_address(
    program: SsaProgram,
    layout: MemoryLayout,
    limit: Option<usize>,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport {
        rule: RULE,
        ..Default::default()
    };
    if limit == Some(0) {
        return Ok((program, report));
    }
    if let Err(why) = Surgery::check(&program) {
        report.refused = Some(why);
        return Ok((program, report));
    }
    let sites = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let values = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
        let paths = BitPaths::compute(&graph, &values, &layout, &[]);
        let live = graph.live();
        (0..graph.ops.len())
            .filter_map(|i| match_site(&graph, &values, &paths, &live, i))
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
        let [off0, off1, off2, off3] = *shared
            .entry((site.base_op, site.stride_value))
            .or_insert_with(|| offsets(&mut surgery, &site));
        let [b0, b1, b2] = site.bits;
        let low = surgery.fresh(true);
        let high = surgery.fresh(true);
        let prefix = surgery.fresh(true);
        let replacement = [
            op(Engine::Flow, Opcode::Vselect, low, &[b1, off1, off0]),
            op(Engine::Flow, Opcode::Vselect, high, &[b1, off3, off2]),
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
            surgery.insert_before(site.address, op, &stamp);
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
