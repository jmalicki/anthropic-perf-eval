//! Header lanes as constant producers, under a declared header-shape precondition.
//!
//! With `header-read`, words 0..7 of the header are one `vload` from the zero word. Words 0..3
//! are rounds, n_nodes, batch size and forest height: the same words on both supported header
//! layouts, and, when the build declares the precondition "the header holds this build's
//! shape" (`ProblemSpec::header_shape_declared`), equal to the shape parameters the build is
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

use super::surgery::recompute_alternatives;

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
pub(crate) fn mark_header_constants(program: &mut SsaProgram, shape: HeaderShape) -> usize {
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
    let recomputed = recompute_alternatives(&program.ops, program.zero_vreg.is_some(), |_| false);
    for (op, alts) in program.ops.iter_mut().zip(recomputed) {
        if op.opcode == Opcode::ConstChoice {
            op.const_alternatives = alts;
        }
    }
    1
}
