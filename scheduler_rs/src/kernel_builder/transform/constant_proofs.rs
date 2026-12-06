//! Authenticate the constant words used by address bounds.

use super::graph::SsaGraph;
use super::supplied_affine_select::{constant_producers, valid_constant_menus};
use super::values::ValueFacts;
use crate::types::{ConstEncoding, Opcode, VReg};

pub(super) fn authentic_constant_words(graph: &SsaGraph, zero: Option<VReg>) -> bool {
    let facts = ValueFacts::uniform_words(graph, zero);
    let canonical = graph.ops.iter().all(|op| {
        // The scalar model always reserves the first two positions for LOAD
        // and FLOW. Later slots name scalar operands through their first tag.
        let scalar_menu = match (op.opcode, op.const_alternatives.as_deref()) {
            (Opcode::ConstChoice, Some([ConstEncoding::Load, ConstEncoding::AddImm { .. }, alu @ ..])) => {
                alu.iter().all(|entry| entry.alu_opcode().is_some())
            }
            (Opcode::ConstChoice, _) => false,
            (_, menu) => menu.is_none(),
        };
        let vector_menu = op
            .vector_const_alternatives
            .as_ref()
            .is_none_or(|menu| op.opcode == Opcode::Vbroadcast && !menu.is_empty());
        // If DCE changes the first supplier, its replacement must still
        // supply the same machine word. Check every annotation, not just
        // the one the scheduler would currently select.
        let tags = op.produces_constant.is_none_or(|tag| {
            op.dest.and_then(|reg| facts.value(graph, reg)).map(|word| word as u32) == Some(tag as u32)
        });
        scalar_menu && vector_menu && tags
    });
    canonical && valid_constant_menus(graph, zero, &facts, &constant_producers(graph), true)
}
