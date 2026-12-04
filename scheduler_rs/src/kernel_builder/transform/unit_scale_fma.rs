//! Reduce vector multiply-adds whose multiplier is a proven uniform 1 or -1.

use std::collections::HashMap;

use super::SsaGraph;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

fn unit_scale(graph: &SsaGraph<'_>, vector: VReg, before: usize, zero: Option<VReg>) -> Option<i32> {
    if !vector.is_vector() || graph.is_redefined(vector) {
        return None;
    }
    let index = graph.def_index(vector).filter(|&index| index < before)?;
    let op = &graph.ops[index];
    match (op.engine, op.opcode, op.srcs.as_slice()) {
        (Engine::Valu, Opcode::Eq, [Operand::VReg(a), Operand::VReg(b)])
            if a == b && (a.is_vector() || Some(*a) == zero) =>
        {
            // The reserved-zero seed compares a vector scratch span with itself.
            Some(1)
        }
        (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(scalar)])
            if scalar.is_scalar() && !graph.is_redefined(*scalar) =>
        {
            let producer = graph.def_index(*scalar).filter(|&producer| producer < index)?;
            let constant = &graph.ops[producer];
            match (constant.engine, constant.opcode, constant.srcs.as_slice()) {
                (Engine::Load, Opcode::Const | Opcode::ConstChoice, [Operand::Imm(value)])
                    if constant.produces_constant == Some(*value) =>
                {
                    match *value as i32 {
                        value @ (-1 | 1) => Some(value),
                        _ => None,
                    }
                }
                _ => None,
            }
        }
        _ => None,
    }
}

pub(crate) fn lower(ops: &mut [SsaOp], vector_group_lanes: &HashMap<VReg, Vec<VReg>>, zero: Option<VReg>) -> usize {
    // Producer proofs here rely on the straight-line emission order.
    if ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)) {
        return 0;
    }
    let graph = SsaGraph::new(ops, vector_group_lanes);
    let live = graph.live();
    let changes: Vec<_> = graph
        .ops
        .iter()
        .enumerate()
        .filter_map(|(index, op)| {
            if !live[index]
                || op.engine != Engine::Valu
                || op.opcode != Opcode::MultiplyAdd
                || !op.dest.is_some_and(|v| v.is_vector())
            {
                return None;
            }
            let [Operand::VReg(a), Operand::VReg(b), Operand::VReg(c)] = op.srcs.as_slice() else { return None };
            if ![a, b, c].iter().all(|reg| reg.is_vector()) {
                return None;
            }
            for (scale, input) in [(*a, *b), (*b, *a)] {
                let opcode = match unit_scale(&graph, scale, index, zero) {
                    Some(1) => Opcode::Add,
                    Some(-1) => Opcode::Sub,
                    _ => continue,
                };
                // The unsigned word encoding of -1 gives c - input modulo 2^32.
                return Some((index, opcode, [Operand::VReg(*c), Operand::VReg(input)]));
            }
            None
        })
        .collect();
    let count = changes.len();
    for (index, opcode, inputs) in changes {
        ops[index].opcode = opcode;
        ops[index].srcs = inputs.into();
    }
    count
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lowers_both_product_positions_without_treating_inputs_as_literals() {
        let scalar = VReg::scalar;
        let vector = VReg::vector;
        let r = Operand::VReg;
        let mut constant = SsaOp::new(0, Engine::Load, Opcode::ConstChoice, Some(scalar(0)), vec![Operand::Imm(-1)]);
        constant.produces_constant = Some(-1);
        let mut ops = vec![
            constant,
            SsaOp::new(1, Engine::Valu, Opcode::Vbroadcast, Some(vector(1)), vec![r(scalar(0))]),
            SsaOp::new(2, Engine::Valu, Opcode::Eq, Some(vector(2)), vec![r(vector(7)), r(vector(7))]),
            SsaOp::new(
                3,
                Engine::Valu,
                Opcode::MultiplyAdd,
                Some(vector(3)),
                vec![r(vector(7)), r(vector(1)), r(vector(8))],
            ),
            SsaOp::new(
                4,
                Engine::Valu,
                Opcode::MultiplyAdd,
                Some(vector(4)),
                vec![r(vector(2)), r(vector(3)), r(vector(8))],
            ),
            SsaOp::new(
                5,
                Engine::Valu,
                Opcode::MultiplyAdd,
                Some(vector(5)),
                vec![r(vector(4)), Operand::Imm(1), r(vector(8))],
            ),
            SsaOp::new(6, Engine::Store, Opcode::Vstore, None, vec![r(scalar(9)), r(vector(5))]),
        ];
        ops.push(SsaOp::new(7, Engine::Flow, Opcode::Jump, None, vec![Operand::Imm(0)]));
        assert_eq!(lower(&mut ops, &HashMap::new(), None), 0);
        ops.pop();
        assert_eq!(lower(&mut ops, &HashMap::new(), None), 2);
        assert_eq!((ops[3].opcode, ops[3].srcs.as_slice()), (Opcode::Sub, [r(vector(8)), r(vector(7))].as_slice()));
        assert_eq!((ops[4].opcode, ops[4].srcs.as_slice()), (Opcode::Add, [r(vector(8)), r(vector(3))].as_slice()));
        assert_eq!(ops[5].opcode, Opcode::MultiplyAdd);
    }
}
