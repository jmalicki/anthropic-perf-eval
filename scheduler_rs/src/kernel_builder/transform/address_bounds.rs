//! Conservative affine intervals for array addresses, including vector lane reads.

use std::ops::Range;

use super::graph::SsaGraph;
use super::values::{Address, MemoryLayout, ValueFacts};
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

/// Check the operand roles before using arithmetic facts. Except in the ISA's
/// literal fields, a concrete slot contains a scratch address, not a value.
pub(super) fn valid_operand_kinds(op: &SsaOp) -> bool {
    let scratch = |src: &Operand, vector| src.as_vreg().is_some_and(|v| v.is_vector() == vector);
    let dest = |vector| op.dest.is_some_and(|v| v.is_vector() == vector);
    match (op.engine, op.opcode, op.srcs.as_slice()) {
        (Engine::Load, Opcode::Const | Opcode::ConstChoice, [Operand::Imm(_)]) => dest(false),
        (Engine::Valu, Opcode::Vbroadcast, [src]) => dest(true) && scratch(src, false),
        (Engine::Flow, Opcode::AddImm, [src, Operand::Imm(_)]) => {
            dest(false) && scratch(src, false)
        }
        (Engine::Flow, code @ (Opcode::Select | Opcode::Vselect | Opcode::SelectChoice), srcs) => {
            let vector = code != Opcode::Select;
            dest(vector) && srcs.iter().all(|src| scratch(src, vector))
        }
        (Engine::Load, Opcode::LoadOffset, [src, Operand::Imm(lane)]) => {
            dest(true) && scratch(src, true) && (0..VLEN as i64).contains(lane)
        }
        (Engine::Load, code @ (Opcode::Load | Opcode::Vload), [address]) => {
            dest(code == Opcode::Vload) && scratch(address, false)
        }
        (Engine::Store, code @ (Opcode::Store | Opcode::Vstore), [address, value]) => {
            op.dest.is_none() && scratch(address, false) && scratch(value, code == Opcode::Vstore)
        }
        (_, Opcode::Const | Opcode::ConstChoice | Opcode::LoadOffset | Opcode::AddImm, _) => false,
        (_, Opcode::Load | Opcode::Vload | Opcode::Store | Opcode::Vstore, _) => false,
        (_, Opcode::Vbroadcast | Opcode::Select | Opcode::Vselect | Opcode::SelectChoice, _) => {
            false
        }
        (Engine::Alu | Engine::Valu, _, srcs) => {
            let vector = op.engine == Engine::Valu;
            dest(vector) && srcs.iter().all(|src| scratch(src, vector))
        }
        _ => true,
    }
}

/// A scalar, or any lane of a vector, is the interval plus a linear combination
/// of the tree, index and value bases, reduced modulo 2^32 by the ISA. Keeping
/// the base difference allows (tree + i) + (values - tree) to cancel exactly.
#[derive(Clone, Copy)]
pub(super) struct Bound {
    base: [i64; 3], // coefficients in tree, index, value order
    pub lo: i64,
    pub hi: i64,
}

impl Bound {
    fn integer(value: i64) -> Self {
        let signed = i64::from(value as i32);
        Self {
            base: [0; 3],
            lo: signed,
            hi: signed,
        }
    }

    fn add(self, rhs: Self) -> Option<Self> {
        let mut base = self.base;
        for (coef, other) in base.iter_mut().zip(rhs.base) {
            *coef = coef.checked_add(other)?;
        }
        Some(Self {
            base,
            lo: self.lo.checked_add(rhs.lo)?,
            hi: self.hi.checked_add(rhs.hi)?,
        })
    }

    fn scale(self, factor: i64) -> Option<Self> {
        if factor == 0 {
            return Some(Self::integer(0));
        }
        let mut base = self.base;
        for coef in &mut base {
            *coef = coef.checked_mul(factor)?;
        }
        let x = self.lo.checked_mul(factor)?;
        let y = self.hi.checked_mul(factor)?;
        Some(Self {
            base,
            lo: x.min(y),
            hi: x.max(y),
        })
    }

    fn point(self) -> Option<i64> {
        (self.base == [0; 3] && self.lo == self.hi).then_some(self.lo)
    }

    pub fn array_access(self, layout: &MemoryLayout, width: i64) -> Option<(Address, i64)> {
        let word = match self.base {
            [1, 0, 0] => layout.tree_word,
            [0, 1, 0] => layout.indices_word,
            [0, 0, 1] => layout.values_word,
            _ => return None,
        };
        let start = Address {
            word,
            offset: self.lo,
        };
        let span = self.hi.checked_sub(self.lo)?.checked_add(width)?;
        // Bound the complete access, including the last lane of a vector load.
        (self.lo >= 0 && self.hi.checked_add(width)? <= layout.extent(start.word)?)
            .then_some((start, span))
    }

    /// Bound all touched words relative to the index base on every admitted
    /// layout. This also handles affine expressions with non-unit base
    /// coefficients and windows crossing an array boundary.
    pub(super) fn physical_access(self, layout: &MemoryLayout, width: i64, headers: &[i64]) -> Option<Range<i64>> {
        if width <= 0 || headers.is_empty() {
            return None;
        }
        let nodes = i128::from(layout.n_nodes?);
        let batch = i128::from(layout.batch_size);
        let mut span: Option<Range<i64>> = None;
        for &header in headers {
            let tree = i128::from(header);
            let index = tree + nodes;
            let values = index + batch;
            let affine = self.base.into_iter().zip([tree, index, values])
                .map(|(coef, base)| i128::from(coef) * base)
                .sum::<i128>();
            let first = affine + i128::from(self.lo);
            let end = affine + i128::from(self.hi) + i128::from(width);
            if first < 0 || end <= first || end > values + batch || end > 1i128 << 32 {
                return None;
            }
            let current = i64::try_from(first - index).ok()?..i64::try_from(end - index).ok()?;
            span = Some(span.map_or(current.clone(), |prior| {
                prior.start.min(current.start)..prior.end.max(current.end)
            }));
        }
        span
    }

    fn union(self, rhs: Self) -> Option<Self> {
        (self.base == rhs.base).then_some(Self {
            base: self.base,
            lo: self.lo.min(rhs.lo),
            hi: self.hi.max(rhs.hi),
        })
    }
}

pub(super) struct AddressBounds<'a> {
    graph: &'a SsaGraph<'a>,
    facts: &'a ValueFacts,
    layout: &'a MemoryLayout,
    bounds: Vec<Option<Bound>>,
}

impl<'a> AddressBounds<'a> {
    pub fn compute(
        graph: &'a SsaGraph<'a>,
        facts: &'a ValueFacts,
        layout: &'a MemoryLayout,
    ) -> Self {
        let mut this = Self {
            graph,
            facts,
            layout,
            bounds: Vec::with_capacity(graph.ops.len()),
        };
        for op in graph.ops {
            let bound = this.eval(op);
            this.bounds.push(bound);
        }
        this
    }

    pub fn reg(&self, reg: VReg) -> Option<Bound> {
        if self.graph.is_redefined(reg) {
            return None;
        }
        if let Some(value) = self.facts.value(self.graph, reg) {
            return Some(Bound::integer(value));
        }
        if let Some(index) = self.graph.def_index(reg) {
            return self.bounds.get(index).copied().flatten();
        }
        if let Some((vector, _)) = self.graph.element_of(reg) {
            // A lane of a header vector read (`header-read`) is a layout pointer.
            if let Some(bound) = self.pointer(reg) {
                return Some(bound);
            }
            return self.reg(vector);
        }
        let lanes = self.graph.group_lanes(reg)?;
        if lanes.len() != VLEN || !lanes.iter().all(VReg::is_scalar) {
            return None;
        }
        let mut lanes = lanes.iter();
        let first = self.reg(*lanes.next()?)?;
        lanes.try_fold(first, |bound, &lane| bound.union(self.reg(lane)?))
    }

    /// The bound of a distinguished layout pointer (plus a constant), if `v` is one.
    fn pointer(&self, v: VReg) -> Option<Bound> {
        let address = self
            .facts
            .address(self.graph, v)
            .filter(|address| self.layout.extent(address.word).is_some())?;
        let words = [self.layout.tree_word, self.layout.indices_word, self.layout.values_word];
        let mut base = [0; 3];
        base[words.iter().position(|&word| word == address.word)?] = 1;
        Some(Bound {
            base,
            lo: address.offset,
            hi: address.offset,
        })
    }

    fn eval(&self, op: &SsaOp) -> Option<Bound> {
        // Only the distinguished layout pointers are invariant across located
        // stores. Other fixed loads can read different values on either side of one.
        if let Some(bound) = op.dest.and_then(|d| self.pointer(d)) {
            return Some(bound);
        }
        let operand = |src: &Operand| match src {
            Operand::VReg(reg) => self.reg(*reg),
            Operand::Imm(_) => None,
        };
        match (op.engine, op.opcode, op.srcs.as_slice()) {
            (Engine::Flow, Opcode::AddImm, [base, Operand::Imm(step)]) => {
                operand(base)?.add(Bound::integer(*step))
            }
            (Engine::Valu, Opcode::Vbroadcast, [src]) => operand(src),
            (Engine::Valu, Opcode::MultiplyAdd, [a, b, c]) => {
                let a = operand(a)?;
                let b = operand(b)?;
                let scaled = if let Some(factor) = a.point() {
                    b.scale(factor)?
                } else {
                    a.scale(b.point()?)?
                };
                scaled.add(operand(c)?)
            }
            (Engine::Flow, Opcode::Select | Opcode::Vselect, [_, a, b]) => {
                operand(a)?.union(operand(b)?)
            }
            (Engine::Alu | Engine::Valu, code, [a, b]) => match code {
                Opcode::Eq | Opcode::Lt => Some(Bound {
                    base: [0; 3],
                    lo: 0,
                    hi: 1,
                }),
                Opcode::And => {
                    let mask = [a, b]
                        .iter()
                        .filter_map(|src| operand(src)?.point())
                        .filter(|&value| value >= 0)
                        .min()?;
                    Some(Bound {
                        base: [0; 3],
                        lo: 0,
                        hi: mask,
                    })
                }
                Opcode::Add => operand(a)?.add(operand(b)?),
                Opcode::Sub => operand(a)?.add(operand(b)?.scale(-1)?),
                Opcode::Mul => {
                    let a = operand(a)?;
                    let b = operand(b)?;
                    if let Some(factor) = a.point() {
                        b.scale(factor)
                    } else {
                        a.scale(b.point()?)
                    }
                }
                _ => None,
            },
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounds_affine_window_through_tree_index_boundary() {
        let layout = MemoryLayout::problem_with_tree(31, 16);
        // For the seven-word header this range starts seven words before
        // the index base and its final lane can read index word zero.
        let pointer = Bound { base: [2, 0, 0], lo: 17, hi: 17 };
        assert!(pointer.array_access(&layout, 8).is_none());
        assert_eq!(pointer.physical_access(&layout, 8, &[7]), Some(-7..1));
        assert_eq!(pointer.physical_access(&layout, 8, &[8]), Some(-6..2));
        assert_eq!(pointer.physical_access(&layout, 8, &[7, 8]), Some(-7..2));
        assert!(pointer.physical_access(&layout, 40, &[7]).is_none());
        assert!(Bound::integer(-1).physical_access(&layout, 1, &[7, 8]).is_none());
    }

    #[test]
    fn translated_tree_range_requires_the_base_terms_to_cancel() {
        let layout = MemoryLayout::problem_with_tree(2047, 256);
        let tree = Bound { base: [1, 0, 0], lo: 255, hi: 510 };
        let delta = Bound { base: [-1, 0, 1], lo: -255, hi: -255 };
        let heap = tree.add(delta).unwrap();
        assert_eq!(heap.array_access(&layout, 1), Some((Address { word: layout.values_word, offset: 0 }, 256)));
        assert!(heap.array_access(&layout, 2).is_none());
        assert!(tree.add(delta.scale(-1).unwrap()).unwrap().array_access(&layout, 1).is_none());
    }

    #[test]
    fn packet_style_address_bounds_include_the_last_lane() {
        fn op(engine: Engine, code: Opcode, dest: VReg, srcs: Vec<Operand>) -> SsaOp {
            SsaOp::new(0, engine, code, Some(dest), srcs)
        }
        let header = VReg::scalar(1);
        let pointer = VReg::scalar(2);
        let pointer_vec = VReg::vector(3);
        let other = VReg::vector(4);
        let bit = VReg::vector(5);
        let bounded = VReg::vector(6);
        let unknown = VReg::vector(7);
        let scalar_mask = VReg::scalar(9);
        let scalar_stride = VReg::scalar(10);
        let mask = VReg::vector(11);
        let stride = VReg::vector(12);
        let const_op = |dest, value| {
            let mut op = op(
                Engine::Load,
                Opcode::ConstChoice,
                dest,
                vec![Operand::Imm(value)],
            );
            op.produces_constant = Some(value);
            op
        };
        let mut header_op = op(
            Engine::Load,
            Opcode::ConstChoice,
            header,
            vec![Operand::Imm(6)],
        );
        header_op.produces_constant = Some(6);
        let ops = [
            header_op,
            const_op(scalar_mask, 1),
            const_op(scalar_stride, 3),
            op(
                Engine::Valu,
                Opcode::Vbroadcast,
                mask,
                vec![Operand::VReg(scalar_mask)],
            ),
            op(
                Engine::Valu,
                Opcode::Vbroadcast,
                stride,
                vec![Operand::VReg(scalar_stride)],
            ),
            op(
                Engine::Load,
                Opcode::Load,
                pointer,
                vec![Operand::VReg(header)],
            ),
            op(
                Engine::Valu,
                Opcode::Vbroadcast,
                pointer_vec,
                vec![Operand::VReg(pointer)],
            ),
            op(
                Engine::Load,
                Opcode::Vload,
                other,
                vec![Operand::VReg(pointer)],
            ),
            op(
                Engine::Valu,
                Opcode::And,
                bit,
                vec![Operand::VReg(other), Operand::VReg(mask)],
            ),
            op(
                Engine::Valu,
                Opcode::MultiplyAdd,
                bounded,
                vec![
                    Operand::VReg(bit),
                    Operand::VReg(stride),
                    Operand::VReg(pointer_vec),
                ],
            ),
            op(
                Engine::Valu,
                Opcode::MultiplyAdd,
                unknown,
                vec![
                    Operand::VReg(other),
                    Operand::VReg(stride),
                    Operand::VReg(pointer_vec),
                ],
            ),
        ];
        assert!(ops.iter().all(valid_operand_kinds));
        let lane = VReg::scalar(8);
        let groups = [(bounded, vec![lane])].into_iter().collect();
        let graph = SsaGraph::new(&ops, &groups);
        let layout = MemoryLayout::problem_with_tree(15, 8);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        let range = bounds.reg(lane).unwrap();
        assert_eq!(
            range.array_access(&layout, 1),
            Some((Address { word: 6, offset: 0 }, 4))
        );
        assert!(range.array_access(&layout, 8).is_none());
        assert!(bounds.reg(unknown).is_none());

        // A fixed tree-word load can vary across stores and cannot serve as a
        // common symbolic base, even when the value facts track its address.
        let mut ops = ops;
        ops[0].srcs[0] = Operand::Imm(8);
        ops[0].produces_constant = Some(8);
        let graph = SsaGraph::new(&ops, &groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        assert_eq!(
            facts.address(&graph, pointer),
            Some(Address { word: 8, offset: 0 })
        );
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert!(bounds.reg(pointer).is_none());
    }

    #[test]
    fn carried_tree_pointer_keeps_whole_window_inside_tree() {
        const TREE_WORD: i64 = 4;
        const HEIGHT: usize = 10;
        let n_nodes = (1 << (HEIGHT + 1)) - 1;
        let layout = MemoryLayout::problem_with_tree(n_nodes, 256);
        let tree = Bound {
            base: [1, 0, 0],
            lo: 0,
            hi: 0,
        };
        let bit = Bound {
            base: [0; 3],
            lo: 0,
            hi: 1,
        };
        let negative_tree = tree.scale(-1).unwrap();
        for lane in [0, VLEN - 1] {
            let lane = lane as i64;
            let width = if lane == 0 { 1 } else { VLEN as i64 };
            let bias = Bound::integer(lane + 2).add(negative_tree).unwrap();
            let step = bias.add(bit.scale(-1).unwrap()).unwrap();
            let mut pointer = tree
                .add(Bound {
                    base: [0; 3],
                    lo: (1 << 8) - 1 - lane,
                    hi: (1 << 9) - 2 - lane,
                })
                .unwrap();

            for depth in 8..=HEIGHT {
                let min = (1 << depth) - 1 - lane;
                let span = (1 << depth) + width - 1;
                assert_eq!(
                    pointer.array_access(&layout, width),
                    Some((
                        Address {
                            word: TREE_WORD,
                            offset: min
                        },
                        span
                    ))
                );
                let doubled = pointer.scale(2).unwrap();
                assert!(doubled.array_access(&layout, width).is_none());
                if depth < HEIGHT {
                    pointer = doubled.add(step).unwrap();
                }
            }
            // An access one word wider would cross into the indices at the deepest level.
            assert!(pointer.array_access(&layout, width + 1).is_none());
        }
    }

    #[test]
    fn refuses_immediates_as_scratch_values_and_invalid_load_offset_lanes() {
        let vector = VReg::vector(1);
        let dest = VReg::vector(2);
        let scalar_src = VReg::scalar(3);
        let mut op = SsaOp::new(
            0,
            Engine::Valu,
            Opcode::And,
            Some(dest),
            vec![Operand::VReg(vector), Operand::Imm(1)],
        );
        assert!(!valid_operand_kinds(&op));
        op.srcs[1] = Operand::VReg(scalar_src);
        assert!(!valid_operand_kinds(&op));
        op.srcs[1] = Operand::VReg(vector);
        assert!(valid_operand_kinds(&op));
        op.dest = Some(scalar_src);
        assert!(!valid_operand_kinds(&op));

        let mut op = SsaOp::new(
            1,
            Engine::Load,
            Opcode::LoadOffset,
            Some(dest),
            vec![Operand::VReg(vector), Operand::Imm(VLEN as i64)],
        );
        assert!(!valid_operand_kinds(&op));
        op.srcs[1] = Operand::Imm(0);
        assert!(valid_operand_kinds(&op));
        op.srcs[0] = Operand::VReg(scalar_src);
        assert!(!valid_operand_kinds(&op));
    }
}
