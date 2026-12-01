//! Header lanes as constant producers, under a declared header-shape precondition.
//!
//! With `header-read`, words 0..7 of the header are one `vload` from the zero word. Words 0..3
//! are rounds, n_nodes, batch size and forest height: the same words on both supported header
//! layouts, and, when the build declares the precondition "the header holds this build's
//! shape" (memory contract precondition `header-matches-shape`, checked by the kernel builder's
//! guard `require_header_shape` when `ProblemSpec::header_lane_constants` asks for this), equal to the shape parameters the build is
//! given. Then those lanes are known constants: this pass records them on the vload
//! (`SsaOp::lane_constants`) and recomputes the ConstChoice alternatives, so ALU-derived
//! alternatives may read them (`types::constant_producers`), and CP-SAT or the `alu-first`
//! greedy policy choose, per constant, whether to derive it from the header or load it.
//!
//! The values come from the build's own parameters, never from literals: a build at another
//! shape derives other expressions (or none). Without the declaration, or without a header
//! vload, nothing changes. Proof obligation: dataflow replay "for benchmark headers" (the
//! checker evaluates header words as the build's shape), on both layouts.

use crate::kernel_builder::SsaProgram;
use crate::types::{MemLocation, MemRegion, Opcode, VLEN};

use super::surgery::recompute_alternatives_depth;

/// The shape values header words 0..3 hold under the precondition.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HeaderShape {
    pub rounds: i64,
    pub n_nodes: i64,
    pub batch_size: i64,
    pub forest_height: i64,
}

impl HeaderShape {
    fn words(&self) -> [i64; 4] {
        [self.rounds, self.n_nodes, self.batch_size, self.forest_height]
    }
}

/// Mark the header vload's lanes 0..3 as known constants and recompute the ConstChoice
/// alternatives. Returns the number of header vloads marked (0 or 1).
pub(crate) fn mark_header_constants(program: &mut SsaProgram, shape: HeaderShape, general_sub: bool) -> usize {
    let header = MemLocation::block(MemRegion::Header, 0, VLEN as u32);
    let Some(idx) = program
        .ops
        .iter()
        .position(|op| op.opcode == Opcode::Vload && op.mem_loc == Some(header))
    else {
        return 0;
    };
    let mut lanes: Vec<Option<i64>> = vec![None; VLEN];
    for (k, v) in shape.words().into_iter().enumerate() {
        lanes[k] = Some(v);
    }
    program.ops[idx].lane_constants = Some(lanes);
    // No derivation-depth limit here: header lanes make large values derivable (255 = 10 + 245).
    // Stage (c): up to 2 general `a - b` alternatives per constant, only into ALU slots left free.
    let recomputed = recompute_alternatives_depth(
        &program.ops, program.zero_vreg.is_some(), |_| false, None, if general_sub { 2 } else { 0 });
    for (op, alts) in program.ops.iter_mut().zip(recomputed) {
        if op.opcode == Opcode::ConstChoice {
            op.const_alternatives = alts;
        }
    }
    1
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{constant_producers, Engine, Operand, SsaOp};

    fn program(with_header_vload: bool) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let six = emit.emit_const_choice(6);
        let _ten = emit.emit_const_choice(10);
        let _twenty_six = emit.emit_const_choice(26);
        let _sum = emit.emit_alu(Opcode::Add, six, six);
        let mut ops = emit.ops;
        if with_header_vload {
            let v = crate::types::VReg::vector(emit.next_vreg_id);
            let mut vload = SsaOp::new(0, Engine::Load, Opcode::Vload, Some(v),
                                       vec![Operand::VReg(emit.zero_vreg.unwrap())]);
            vload.mem_loc = Some(MemLocation::block(MemRegion::Header, 0, VLEN as u32));
            ops.insert(0, vload);
            emit.next_vreg_id += 1;
        }
        SsaProgram {
            ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        }
    }

    const SHAPE: HeaderShape = HeaderShape { rounds: 4, n_nodes: 2047, batch_size: 64, forest_height: 10 };

    /// Without lane constants the producer map is the old one: per value, the first op (in op
    /// order) whose `produces_constant` is that value, lane 0.
    #[test]
    fn producers_without_lanes_are_the_first_constant_ops() {
        let p = program(true);
        let got = constant_producers(&p.ops, false);
        for (v, ps) in &got {
            let first = p.ops.iter().position(|o| o.produces_constant == Some(*v)).unwrap();
            assert_eq!(ps[0], (first, 0));
        }
        assert!(p.ops.iter().all(|o| o.lane_constants.is_none()));
    }

    #[test]
    fn marking_records_the_build_shape_on_the_header_vload_only() {
        let mut p = program(true);
        assert_eq!(mark_header_constants(&mut p, SHAPE, false), 1);
        let marked: Vec<_> = p.ops.iter().filter(|o| o.lane_constants.is_some()).collect();
        assert_eq!(marked.len(), 1);
        assert_eq!(marked[0].lane_constants.as_ref().unwrap()[..4], [Some(4), Some(2047), Some(64), Some(10)]);
        assert!(marked[0].lane_constants.as_ref().unwrap()[4..].iter().all(Option::is_none));
        // Another shape gives other values (never reused).
        let mut q = program(true);
        mark_header_constants(&mut q, HeaderShape { rounds: 16, batch_size: 256, ..SHAPE }, false);
        let lanes = q.ops.iter().find_map(|o| o.lane_constants.clone()).unwrap();
        assert_eq!(lanes[..4], [Some(16), Some(2047), Some(256), Some(10)]);
        // Recomputed alternatives read the lanes: 26 = 10 + 16 (16 = rounds lane of `q`).
        let alts = q.ops.iter().find(|o| o.produces_constant == Some(26)).unwrap().const_alternatives.clone().unwrap();
        assert!(alts.contains(&crate::types::ConstEncoding::Add { a_value: 10, b_value: 16 }), "{:?}", alts);
        // The lanes are producers: value 64 (batch) at the vload, lane 2.
        assert_eq!(constant_producers(&p.ops, false)[&64][0], (0, 2));
    }

    /// Stage (c): with header lanes 16 and 10 available, 6 gets `16 - 10`; not without (c).
    #[test]
    fn general_sub_offers_a_minus_b_of_available_values() {
        let full = HeaderShape { rounds: 16, n_nodes: 2047, batch_size: 256, forest_height: 10 };
        let sub = crate::types::ConstEncoding::Sub { a_value: 16, b_value: 10 };
        let mut p = program(true);
        mark_header_constants(&mut p, full, true);
        let six = p.ops.iter().find(|o| o.produces_constant == Some(6)).unwrap();
        assert!(six.const_alternatives.as_ref().unwrap().contains(&sub), "{:?}", six.const_alternatives);
        let mut q = program(true);
        mark_header_constants(&mut q, full, false);
        let six = q.ops.iter().find(|o| o.produces_constant == Some(6)).unwrap();
        assert!(!six.const_alternatives.as_ref().unwrap().contains(&sub));
    }

    #[test]
    fn no_header_vload_no_change() {
        let mut p = program(false);
        let before: Vec<_> = p.ops.iter().map(|o| o.const_alternatives.clone()).collect();
        assert_eq!(mark_header_constants(&mut p, SHAPE, false), 0);
        assert!(p.ops.iter().all(|o| o.lane_constants.is_none()));
        assert_eq!(p.ops.iter().map(|o| o.const_alternatives.clone()).collect::<Vec<_>>(), before);
    }
}
