//! Conservative affine intervals for array addresses, including vector lane reads.

use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap};
use std::ops::Range;

use super::graph::SsaGraph;
use super::values::{Address, MemoryLayout, ValueFacts};
use crate::types::{ConstEncoding, Engine, Opcode, Operand, SsaOp, VReg, VLEN};

/// Check every scalar constant choice and its actual first tagged suppliers.
/// The scheduler selects suppliers by the first `produces_constant` tag, so
/// arithmetic tags alone are not a proof of an encoding's runtime value.
fn checked_constant_choices(graph: &SsaGraph, zero: Option<VReg>) -> bool {
    // Optimize may add an implicit AddImm even to a Load-only choice, so all
    // accepted constant facts require the scheduler's immutable zero contract.
    if zero.is_none() {
        return false;
    }
    if zero.is_some_and(|z| !z.is_scalar() || graph.def_index(z).is_some() || graph.element_of(z).is_some()) {
        return false;
    }
    let mut suppliers = HashMap::new();
    for (i, op) in graph.ops.iter().enumerate() {
        if let Some(value) = op.produces_constant {
            suppliers.entry(value).or_insert(i);
        }
    }
    fn check(
        i: usize,
        graph: &SsaGraph,
        zero: Option<VReg>,
        suppliers: &HashMap<i64, usize>,
        active: &mut BTreeSet<usize>,
        done: &mut BTreeSet<usize>,
    ) -> bool {
        if done.contains(&i) {
            return true;
        }
        if !active.insert(i) {
            return false;
        }
        let op = &graph.ops[i];
        let valid = (|| {
            let [Operand::Imm(value)] = op.srcs.as_slice() else { return None };
            if op.engine != Engine::Load
                || !op.dest.is_some_and(|d| d.is_scalar())
                || op.produces_constant != Some(*value)
            {
                return None;
            }
            match op.opcode {
                Opcode::Const => Some(true),
                Opcode::ConstChoice => {
                    let alternatives = op.const_alternatives.as_ref().filter(|a| !a.is_empty())?;
                    for enc in alternatives {
                        let word = match enc {
                            ConstEncoding::Load => *value as u32,
                            ConstEncoding::AddImm { value } => {
                                if zero.is_none() {
                                    return None;
                                }
                                *value as u32
                            }
                            ConstEncoding::Add { a_value, b_value } => (*a_value as u32).wrapping_add(*b_value as u32),
                            ConstEncoding::Sub { a_value, b_value } => (*a_value as u32).wrapping_sub(*b_value as u32),
                            ConstEncoding::Mul { a_value, b_value } => (*a_value as u32).wrapping_mul(*b_value as u32),
                            ConstEncoding::Shift { base_value, shift_amount } if *shift_amount < 32 => {
                                (*base_value as u32).wrapping_shl(*shift_amount as u32)
                            }
                            _ => return None,
                        };
                        if word != *value as u32 {
                            return None;
                        }
                        for dependency in enc.dependencies() {
                            if dependency == 0 && zero.is_some() && !suppliers.contains_key(&dependency) {
                                continue;
                            }
                            let supplier = *suppliers.get(&dependency)?;
                            if !check(supplier, graph, zero, suppliers, active, done) {
                                return None;
                            }
                        }
                    }
                    Some(true)
                }
                _ => None,
            }
        })()
        .unwrap_or(false);
        active.remove(&i);
        if valid {
            done.insert(i);
        }
        valid
    }
    let mut active = BTreeSet::new();
    let mut done = BTreeSet::new();
    graph
        .ops
        .iter()
        .enumerate()
        .filter(|(_, op)| op.opcode == Opcode::ConstChoice)
        .all(|(i, _)| check(i, graph, zero, &suppliers, &mut active, &mut done))
}

/// Check the operand roles before using arithmetic facts. Except in the ISA's
/// literal fields, a concrete slot contains a scratch address, not a value.
pub(super) fn valid_operand_kinds(op: &SsaOp) -> bool {
    let scratch = |src: &Operand, vector| src.as_vreg().is_some_and(|v| v.is_vector() == vector);
    let dest = |vector| op.dest.is_some_and(|v| v.is_vector() == vector);
    match (op.engine, op.opcode, op.srcs.as_slice()) {
        (Engine::Load, Opcode::Const | Opcode::ConstChoice, [Operand::Imm(_)]) => dest(false),
        (Engine::Valu, Opcode::Vbroadcast, [src]) => dest(true) && scratch(src, false),
        (Engine::Flow, Opcode::AddImm, [src, Operand::Imm(_)]) => dest(false) && scratch(src, false),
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
        (_, Opcode::Vbroadcast | Opcode::Select | Opcode::Vselect | Opcode::SelectChoice, _) => false,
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
    /// Congruence: every value is `lo + t * step` for an integer t (0 = only the bounds are
    /// known when lo < hi, or the exact point when lo == hi). Lets a lane of a strided record
    /// load name exactly the words it can read (stored-pointer bound).
    pub step: i64,
}

fn gcd(a: i64, b: i64) -> i64 {
    let (mut a, mut b) = (a.unsigned_abs(), b.unsigned_abs());
    while b != 0 {
        (a, b) = (b, a % b);
    }
    a as i64
}

fn signed_word(value: i128) -> i64 {
    i64::from(value as i32)
}

impl Bound {
    fn integer(value: i64) -> Self {
        let signed = i64::from(value as i32);
        Self { base: [0; 3], lo: signed, hi: signed, step: 0 }
    }

    /// The step of a congruence, with an inexact interval (lo < hi, step 0) meaning step 1.
    fn stride(self) -> i64 {
        if self.lo == self.hi {
            0
        } else if self.step == 0 {
            1
        } else {
            self.step
        }
    }

    /// Translate both offsets by the same multiple of 2^32. The bound
    /// still overapproximates the same machine words, with a smaller origin.
    fn with_offsets(base: [i64; 3], lo: i128, hi: i128, step: i64) -> Option<Self> {
        let width = i64::try_from(hi - lo).ok()?;
        let lo = signed_word(lo);
        Some(Self { base, lo, hi: lo.checked_add(width)?, step })
    }

    fn add(self, rhs: Self) -> Option<Self> {
        let base = std::array::from_fn(|i| signed_word(i128::from(self.base[i]) + i128::from(rhs.base[i])));
        Self::with_offsets(
            base,
            i128::from(self.lo) + i128::from(rhs.lo),
            i128::from(self.hi) + i128::from(rhs.hi),
            gcd(self.stride(), rhs.stride()),
        )
    }

    fn scale(self, factor: i64) -> Option<Self> {
        if factor == 0 {
            return Some(Self::integer(0));
        }
        let factor = i128::from(factor);
        let base = self.base.map(|coef| signed_word(i128::from(coef) * factor));
        // For x = base + lo + k * stride, multiplication reduces the
        // origin and the stride independently modulo 2^32. Keep k's finite
        // extent, including when the reduced stride is negative or zero.
        let stride = self.stride();
        let count = if stride == 0 { 0 } else { (i128::from(self.hi) - i128::from(self.lo)) / i128::from(stride) };
        let step = signed_word(i128::from(stride) * factor);
        let first = i128::from(self.lo) * factor;
        let last = first + count * i128::from(step);
        Self::with_offsets(base, first.min(last), first.max(last), step.abs())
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
        let start = Address { word, offset: self.lo };
        let span = self.hi.checked_sub(self.lo)?.checked_add(width)?;
        // Bound the complete access, including the last lane of a vector load.
        (self.lo >= 0 && self.hi.checked_add(width)? <= layout.extent(start.word)?).then_some((start, span))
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
            let affine = self
                .base
                .into_iter()
                .zip([tree, index, values])
                .map(|(coef, base)| i128::from(coef) * base)
                .sum::<i128>();
            let first = affine + i128::from(self.lo);
            let end = affine + i128::from(self.hi) + i128::from(width);
            if first < 0 || end <= first || end > values + batch || end > 1i128 << 32 {
                return None;
            }
            let current = i64::try_from(first - index).ok()?..i64::try_from(end - index).ok()?;
            span =
                Some(span.map_or(current.clone(), |prior| prior.start.min(current.start)..prior.end.max(current.end)));
        }
        span
    }

    fn union(self, rhs: Self) -> Option<Self> {
        (self.base == rhs.base).then_some(Self {
            base: self.base,
            lo: self.lo.min(rhs.lo),
            hi: self.hi.max(rhs.hi),
            step: gcd(gcd(self.stride(), rhs.stride()), self.lo - rhs.lo),
        })
    }

    /// Every word offset (relative to `base`) this bound plus `lane` can name, if few.
    fn words(self, lane: i64, limit: usize) -> Option<Vec<i64>> {
        let step = self.stride();
        if step == 0 {
            return Some(vec![self.lo.checked_add(lane)?]);
        }
        let count = usize::try_from((self.hi - self.lo) / step).ok()? + 1;
        (count <= limit).then(|| (0..count as i64).map(|t| self.lo + lane + t * step).collect())
    }
}

pub(super) struct AddressBounds<'a> {
    graph: &'a SsaGraph<'a>,
    facts: &'a ValueFacts,
    layout: &'a MemoryLayout,
    bounds: Vec<Option<Bound>>,
    /// Stored-pointer bounds of load lanes, computed on demand: (load op, lane) -> bound.
    loaded: RefCell<HashMap<(usize, i64), Option<Bound>>>,
    /// Whether the source already contains every materialized memory edge.
    full_memory_order: RefCell<Option<bool>>,
    checked_choices: RefCell<HashMap<Option<VReg>, bool>>,
}

/// Largest word set a strided access may name before the stored-pointer bound gives up.
const WORD_LIMIT: usize = 4096;

/// Strides (record widths) for which the stored-pointer bound is Z3-checked
/// (verification/rewrites.py `STORED_POINTER_STRIDES`, R37-lane-class); 0 is an exact address. A symbolic stride timed out in Z3, so the analysis asserts membership here.
const PROVED_STRIDES: [i64; 8] = [0, 1, 2, 3, 4, 5, 7, 8];

type Lane = (VReg, usize);

enum ExactAddress {
    Predicate(Lane),
    Unsupported,
}

impl<'a> AddressBounds<'a> {
    pub fn compute(graph: &'a SsaGraph<'a>, facts: &'a ValueFacts, layout: &'a MemoryLayout) -> Self {
        let mut this = Self {
            graph,
            facts,
            layout,
            bounds: Vec::with_capacity(graph.ops.len()),
            loaded: RefCell::new(HashMap::new()),
            full_memory_order: RefCell::new(None),
            checked_choices: RefCell::new(HashMap::new()),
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
            if let Some(bound) = self.bounds.get(index).copied().flatten() {
                return Some(bound);
            }
            // A scalar load: its value is the stored-pointer bound of the word it reads.
            let op = &self.graph.ops[index];
            if op.engine == Engine::Load && op.opcode == Opcode::Load {
                return self.load_lane(index, 0);
            }
            return None;
        }
        if let Some((vector, lane)) = self.graph.element_of(reg) {
            // A lane of a header vector read (`header-read`) is a layout pointer.
            if let Some(bound) = self.pointer(reg) {
                return Some(bound);
            }
            if let Some(index) = self.graph.def_index(vector) {
                let op = &self.graph.ops[index];
                if op.engine == Engine::Load && op.opcode == Opcode::Vload {
                    if let Some(bound) = self.load_lane(index, lane as i64) {
                        return Some(bound);
                    }
                }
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

    /// Stored-pointer bound of lane `lane` of load op `index` (docs/research/deep-pointer-word.md;
    /// R37 in verification/rewrites.py: init, preserve and conclude for any number of stores, and the lane-class arithmetic per proved stride). The load's words for
    /// that lane are named exactly by its address bound and congruence. Every store before it in
    /// program order that may write one of those words must have a proven address (an unknown
    /// store address refuses) and a bounded stored value for the lane that hits; every word must
    /// be definitely written first by a store at an exact address (else input data could be
    /// read: refuse). The result is the hull of the possible stored values.
    fn load_lane(&self, index: usize, lane: i64) -> Option<Bound> {
        if let Some(cached) = self.loaded.borrow().get(&(index, lane)) {
            return *cached;
        }
        // Break cycles (a store value depending on this load) by refusing while computing.
        self.loaded.borrow_mut().insert((index, lane), None);
        let result = self.compute_load_lane(index, lane);
        self.loaded.borrow_mut().insert((index, lane), result);
        result
    }

    fn compute_load_lane(&self, index: usize, lane: i64) -> Option<Bound> {
        let load = &self.graph.ops[index];
        let address = self.reg(load.srcs.first()?.as_vreg()?)?;
        self.load_lane_at(index, lane, address)
    }

    /// Bound the stored pointer when this load takes a specified address.
    /// The caller must prove that address (or an overapproximation of it).
    fn load_lane_at(&self, index: usize, lane: i64, address: Bound) -> Option<Bound> {
        let load = &self.graph.ops[index];
        // The Z3 check assumes no wraparound: every word the load can read is in the image
        // on every admitted header layout.
        if !PROVED_STRIDES.contains(&address.stride())
            || address.physical_access(self.layout, VLEN as i64, &[7, 8]).is_none()
        {
            return None;
        }
        let wanted: BTreeSet<i64> = address.words(lane, WORD_LIMIT)?.into_iter().collect();
        let mut covered = BTreeSet::new();
        let mut hull: Option<Bound> = None;
        // Every store of the program, before or after the load in program order. The bound is
        // a statement about program order (R37); a legal schedule keeps it only when each store
        // that can hit the loaded words is ordered against the load by a memory edge, i.e. its
        // annotation may alias the load's. A store whose words cannot be proven separate and
        // whose annotation does not alias refuses the bound.
        let ordered = |store: &SsaOp| store.mem_loc.zip(load.mem_loc).is_some_and(|(s, l)| s.may_alias(&l));
        for (position, store) in self.graph.ops.iter().enumerate() {
            if !store.writes_memory() || position == index {
                continue;
            }
            let before = position < index;
            let (Some(Operand::VReg(target)), Some(Operand::VReg(value))) = (store.srcs.first(), store.srcs.get(1))
            else {
                return None;
            };
            let target = self.reg(*target)?;
            let width = if store.opcode == Opcode::Vstore { VLEN as i64 } else { 1 };
            // The same no-wraparound guarantee as the load: offsets compare as integers only if
            // neither address wraps modulo 2^32.
            let theirs = target.physical_access(self.layout, width, &[7, 8])?;
            if target.base != address.base {
                // Different layout terms: only provably separate physical words may pass.
                let ours = address.physical_access(self.layout, VLEN as i64, &[7, 8])?;
                if theirs.start < ours.end && ours.start < theirs.end {
                    return None;
                }
                continue;
            }
            let lanes = self.graph.group_lanes(*value);
            for j in 0..width {
                let words = target.words(j, WORD_LIMIT)?;
                if !words.iter().any(|w| wanted.contains(w)) {
                    continue;
                }
                if !ordered(store) {
                    return None;
                }
                if !before {
                    // Ordered after the load by its memory edge: it cannot reach this load.
                    continue;
                }
                let stored = match lanes {
                    Some(lanes) => self.reg(*lanes.get(j as usize)?)?,
                    None => self.reg(*value)?,
                };
                hull = Some(match hull {
                    None => stored,
                    Some(h) => h.union(stored)?,
                });
                if target.stride() == 0 {
                    covered.insert(target.lo + j);
                }
            }
        }
        (covered.is_superset(&wanted)).then_some(hull?)
    }

    /// Check one packet field against the load address it would replace.
    ///
    /// For each shared predicate assignment, resolve the packet address first, then
    /// prove the value of that exact memory word. An interval hull of the whole
    /// packet table would forget which field each predicate assignment selects.
    pub(super) fn loaded_address_is(&self, packet: usize, field: usize, expected: (VReg, usize)) -> bool {
        let Some(address) = self.graph.ops[packet].srcs.first().and_then(Operand::as_vreg) else {
            return false;
        };
        self.check_field(packet, field, (address, 0), expected, &mut Vec::new())
    }

    /// Prove one modular word difference for two fields of the *same* packet.
    /// Enumerate every possible record address before comparing values: taking
    /// independent hulls would lose the row correlation. The underlying load
    /// proof rejects uncovered words, unproved aliases, and unordered stores.
    pub(super) fn loaded_fields_difference(
        &self,
        packet: usize,
        first: usize,
        second: usize,
        zero: Option<VReg>,
    ) -> Option<u32> {
        if first >= VLEN || second >= VLEN {
            return None;
        }
        // Provenance may consult lanes of any defined vector upstream of the
        // packet. Reject ambiguous physical writers before using graph facts.
        let mut owned = BTreeSet::new();
        for owner in self.graph.ops.iter().filter_map(|op| op.dest) {
            if let Some(lanes) = self.graph.group_lanes(owner) {
                if lanes.len() != VLEN
                    || lanes.iter().any(|v| !v.is_scalar() || self.graph.def_index(*v).is_some() || !owned.insert(*v))
                {
                    return None;
                }
            }
        }
        let load = self.graph.ops.get(packet)?;
        let [Operand::VReg(address)] = load.srcs.as_slice() else { return None };
        if (load.engine, load.opcode) != (Engine::Load, Opcode::Vload)
            || !load.dest.is_some_and(|d| d.is_vector())
            || !address.is_scalar()
            || self.graph.ops.iter().map(|op| op.id).collect::<BTreeSet<_>>().len() != self.graph.ops.len()
            || self.graph.ops.iter().any(|op| {
                !valid_operand_kinds(op)
                    || op.vector_const_alternatives.is_some()
                    || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)
            })
            || self.graph.ops.iter().filter_map(|op| op.dest).any(|v| self.facts.relies_on_assumption(self.graph, v))
        {
            return None;
        }
        let checked = self.checked_choices.borrow().get(&zero).copied();
        let checked = checked.unwrap_or_else(|| {
            let valid = checked_constant_choices(self.graph, zero);
            self.checked_choices.borrow_mut().insert(zero, valid);
            valid
        });
        if !checked {
            return None;
        }
        // Recompute complete alias precedences and require them in the actual
        // scheduler input, including every recursively consulted load. The
        // scheduler may prune implied edges; conservatively refuse those cases
        // until a separate path proof is available.
        let cached = *self.full_memory_order.borrow();
        let ordered = cached.unwrap_or_else(|| {
            let mut complete = self.graph.ops.to_vec();
            let valid = crate::kernel_builder::memory_deps::materialize_memory_dependencies(&mut complete).is_ok()
                && complete
                    .iter()
                    .enumerate()
                    .all(|(i, op)| op.mem_deps.iter().all(|edge| self.graph.ops[i].mem_deps.contains(edge)));
            *self.full_memory_order.borrow_mut() = Some(valid);
            valid
        });
        if !ordered {
            return None;
        }
        let bound = self.reg(*address)?;
        let mut difference = None;
        // Bound compile-time work independently of the general interval limit.
        for offset in bound.words(0, 64)? {
            let row = Bound { base: bound.base, lo: offset, hi: offset, step: 0 };
            let a = self.load_lane_at(packet, first as i64, row)?;
            let b = self.load_lane_at(packet, second as i64, row)?;
            if a.base != b.base || a.lo != a.hi || b.lo != b.hi {
                return None;
            }
            let delta = (b.lo as u32).wrapping_sub(a.lo as u32);
            if difference.is_some_and(|old| old != delta) {
                return None;
            }
            difference = Some(delta);
        }
        difference
    }

    fn check_field(
        &self,
        packet: usize,
        field: usize,
        address: Lane,
        expected: Lane,
        cases: &mut Vec<(Lane, bool)>,
    ) -> bool {
        let result = self.exact_lane(address, cases, 24).and_then(|address| {
            let expected = self.exact_lane(expected, cases, 24)?;
            let stored = self.load_lane_at(packet, field as i64, address).ok_or(ExactAddress::Unsupported)?;
            Ok(stored.lo == stored.hi
                && expected.lo == expected.hi
                && stored.base == expected.base
                && stored.lo as u32 == expected.lo as u32)
        });
        match result {
            Ok(equal) => equal,
            Err(ExactAddress::Predicate(predicate)) if cases.len() < 2 => {
                for value in [false, true] {
                    cases.push((predicate, value));
                    let equal = self.check_field(packet, field, address, expected, cases);
                    cases.pop();
                    if !equal {
                        return false;
                    }
                }
                true
            }
            Err(_) => false,
        }
    }

    fn exact_lane(&self, (reg, lane): Lane, cases: &[(Lane, bool)], depth: usize) -> Result<Bound, ExactAddress> {
        if depth == 0 || self.graph.is_redefined(reg) {
            return Err(ExactAddress::Unsupported);
        }
        if let Some(value) = self.facts.value(self.graph, reg) {
            return Ok(Bound::integer(value));
        }
        if let Some(bound) = self.pointer(reg) {
            return Ok(bound);
        }
        let Some(op) = self.graph.def_op(reg) else {
            let source = self
                .graph
                .element_of(reg)
                .or_else(|| self.graph.group_lanes(reg)?.get(lane).map(|&lane_reg| (lane_reg, 0)))
                .ok_or(ExactAddress::Unsupported)?;
            return self.exact_lane(source, cases, depth - 1);
        };
        let argument = |operand: &Operand| {
            let value = operand.as_vreg().ok_or(ExactAddress::Unsupported)?;
            self.exact_lane((value, if value.is_vector() { lane } else { 0 }), cases, depth - 1)
        };
        let scale =
            |a: Bound, b: Bound| a.point().and_then(|k| b.scale(k)).or_else(|| b.point().and_then(|k| a.scale(k)));
        let arithmetic = match (op.engine, op.opcode, op.srcs.as_slice()) {
            (Engine::Valu, Opcode::Vbroadcast, [a]) => Some(argument(a)?),
            (Engine::Flow, Opcode::AddImm, [a, Operand::Imm(k)]) => argument(a)?.add(Bound::integer(*k)),
            (Engine::Alu | Engine::Valu, Opcode::Add, [a, b]) => argument(a)?.add(argument(b)?),
            (Engine::Alu | Engine::Valu, Opcode::Sub, [a, b]) => {
                let a = argument(a)?;
                argument(b)?.scale(-1).and_then(|b| a.add(b))
            }
            (Engine::Alu | Engine::Valu, Opcode::Mul, [a, b]) => scale(argument(a)?, argument(b)?),
            (Engine::Valu, Opcode::MultiplyAdd, [a, b, c]) => {
                let scaled = scale(argument(a)?, argument(b)?).ok_or(ExactAddress::Unsupported)?;
                scaled.add(argument(c)?)
            }
            (Engine::Alu | Engine::Valu, Opcode::And | Opcode::Eq | Opcode::Lt, [a, b])
                if op.opcode != Opcode::And
                    || [a, b]
                        .into_iter()
                        .any(|src| src.as_vreg().and_then(|v| self.facts.value(self.graph, v)) == Some(1)) =>
            {
                let predicate = (reg, lane);
                return cases
                    .iter()
                    .find(|(key, _)| *key == predicate)
                    .map(|(_, value)| Bound::integer(i64::from(*value)))
                    .ok_or(ExactAddress::Predicate(predicate));
            }
            _ => None,
        };
        arithmetic.ok_or(ExactAddress::Unsupported)
    }

    /// The bound of a distinguished layout pointer (plus a constant), if `v` is one.
    fn pointer(&self, v: VReg) -> Option<Bound> {
        let address = self.facts.address(self.graph, v).filter(|address| self.layout.extent(address.word).is_some())?;
        let words = [self.layout.tree_word, self.layout.indices_word, self.layout.values_word];
        let mut base = [0; 3];
        base[words.iter().position(|&word| word == address.word)?] = 1;
        Some(Bound { base, lo: address.offset, hi: address.offset, step: 0 })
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
            (Engine::Flow, Opcode::AddImm, [base, Operand::Imm(step)]) => operand(base)?.add(Bound::integer(*step)),
            (Engine::Valu, Opcode::Vbroadcast, [src]) => operand(src),
            (Engine::Valu, Opcode::MultiplyAdd, [a, b, c]) => {
                let a = operand(a)?;
                let b = operand(b)?;
                let scaled = if let Some(factor) = a.point() { b.scale(factor)? } else { a.scale(b.point()?)? };
                scaled.add(operand(c)?)
            }
            (Engine::Flow, Opcode::Select | Opcode::Vselect, [_, a, b]) => operand(a)?.union(operand(b)?),
            (Engine::Alu | Engine::Valu, code, [a, b]) => match code {
                Opcode::Eq | Opcode::Lt => Some(Bound { base: [0; 3], lo: 0, hi: 1, step: 1 }),
                Opcode::And => {
                    let mask =
                        [a, b].iter().filter_map(|src| operand(src)?.point()).filter(|&value| value >= 0).min()?;
                    Some(Bound { base: [0; 3], lo: 0, hi: mask, step: 1 })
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
    fn modular_record_stride_preserves_the_finite_carried_address_range() {
        let layout = MemoryLayout::problem_with_tree(2047, 256);
        let factor = i64::from(0xaaaa_aaacu32 as i32);
        let origin = Bound { base: [0, 1, 0], lo: 120, hi: 120, step: 0 };
        let records = Bound { hi: 120 + 3 * 127, step: 3, ..origin };
        let bias = Bound { base: [1, 0, 0], lo: 507, hi: 507, step: 0 }
            .add(origin.scale(factor).unwrap().scale(-1).unwrap())
            .unwrap();
        let digits = Bound { base: [0; 3], lo: -3, hi: 0, step: 1 };
        let address = records.scale(factor).unwrap().add(bias).unwrap().add(digits).unwrap();
        assert_eq!(address.physical_access(&layout, 8, &[7, 8]), Some(-1543..-1024));
        for header in [7u32, 8] {
            let indices = header + 2047;
            let bias = (header + 507).wrapping_sub((indices + 120).wrapping_mul(factor as u32));
            let footprint = address.physical_access(&layout, 8, &[i64::from(header)]).unwrap();
            for record in 0..128 {
                for digit in 0..4 {
                    let start =
                        (indices + 120 + 3 * record).wrapping_mul(factor as u32).wrapping_add(bias).wrapping_sub(digit);
                    assert!((0..8).all(|lane| footprint.contains(&(i64::from(start + lane) - i64::from(indices)))));
                }
            }
        }
        let unknown_stride = Bound { step: 1, ..records };
        let overapprox = unknown_stride.scale(factor).unwrap().add(bias).unwrap().add(digits).unwrap();
        assert!(overapprox.physical_access(&layout, 8, &[7, 8]).is_none());
    }

    #[test]
    fn bounds_affine_window_through_tree_index_boundary() {
        let layout = MemoryLayout::problem_with_tree(31, 16);
        // For the seven-word header this range starts seven words before
        // the index base and its final lane can read index word zero.
        let pointer = Bound { base: [2, 0, 0], lo: 17, hi: 17, step: 0 };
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
        let tree = Bound { base: [1, 0, 0], lo: 255, hi: 510, step: 0 };
        let delta = Bound { base: [-1, 0, 1], lo: -255, hi: -255, step: 0 };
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
            let mut op = op(Engine::Load, Opcode::ConstChoice, dest, vec![Operand::Imm(value)]);
            op.produces_constant = Some(value);
            op
        };
        let mut header_op = op(Engine::Load, Opcode::ConstChoice, header, vec![Operand::Imm(6)]);
        header_op.produces_constant = Some(6);
        let ops = [
            header_op,
            const_op(scalar_mask, 1),
            const_op(scalar_stride, 3),
            op(Engine::Valu, Opcode::Vbroadcast, mask, vec![Operand::VReg(scalar_mask)]),
            op(Engine::Valu, Opcode::Vbroadcast, stride, vec![Operand::VReg(scalar_stride)]),
            op(Engine::Load, Opcode::Load, pointer, vec![Operand::VReg(header)]),
            op(Engine::Valu, Opcode::Vbroadcast, pointer_vec, vec![Operand::VReg(pointer)]),
            op(Engine::Load, Opcode::Vload, other, vec![Operand::VReg(pointer)]),
            op(Engine::Valu, Opcode::And, bit, vec![Operand::VReg(other), Operand::VReg(mask)]),
            op(
                Engine::Valu,
                Opcode::MultiplyAdd,
                bounded,
                vec![Operand::VReg(bit), Operand::VReg(stride), Operand::VReg(pointer_vec)],
            ),
            op(
                Engine::Valu,
                Opcode::MultiplyAdd,
                unknown,
                vec![Operand::VReg(other), Operand::VReg(stride), Operand::VReg(pointer_vec)],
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
        assert_eq!(range.array_access(&layout, 1), Some((Address { word: 6, offset: 0 }, 4)));
        assert!(range.array_access(&layout, 8).is_none());
        assert!(bounds.reg(unknown).is_none());

        // A fixed tree-word load can vary across stores and cannot serve as a
        // common symbolic base, even when the value facts track its address.
        let mut ops = ops;
        ops[0].srcs[0] = Operand::Imm(8);
        ops[0].produces_constant = Some(8);
        let graph = SsaGraph::new(&ops, &groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        assert_eq!(facts.address(&graph, pointer), Some(Address { word: 8, offset: 0 }));
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert!(bounds.reg(pointer).is_none());
    }

    #[test]
    fn carried_tree_pointer_keeps_whole_window_inside_tree() {
        const TREE_WORD: i64 = 4;
        const HEIGHT: usize = 10;
        let n_nodes = (1 << (HEIGHT + 1)) - 1;
        let layout = MemoryLayout::problem_with_tree(n_nodes, 256);
        let tree = Bound { base: [1, 0, 0], lo: 0, hi: 0, step: 0 };
        let bit = Bound { base: [0; 3], lo: 0, hi: 1, step: 0 };
        let negative_tree = tree.scale(-1).unwrap();
        for lane in [0, VLEN - 1] {
            let lane = lane as i64;
            let width = if lane == 0 { 1 } else { VLEN as i64 };
            let bias = Bound::integer(lane + 2).add(negative_tree).unwrap();
            let step = bias.add(bit.scale(-1).unwrap()).unwrap();
            let mut pointer =
                tree.add(Bound { base: [0; 3], lo: (1 << 8) - 1 - lane, hi: (1 << 9) - 2 - lane, step: 0 }).unwrap();

            for depth in 8..=HEIGHT {
                let min = (1 << depth) - 1 - lane;
                let span = (1 << depth) + width - 1;
                assert_eq!(
                    pointer.array_access(&layout, width),
                    Some((Address { word: TREE_WORD, offset: min }, span))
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
        let mut op = SsaOp::new(0, Engine::Valu, Opcode::And, Some(dest), vec![Operand::VReg(vector), Operand::Imm(1)]);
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

    /// Stored-pointer bound (R37): a strided record table
    /// whose pointer lanes the setup stored bounds those lanes of a record load; a data lane,
    /// or a table nobody wrote first, is refused.
    #[test]
    fn stored_pointer_lanes_are_bounded_only_when_written_first() {
        use std::collections::HashMap;
        fn op(engine: Engine, code: Opcode, dest: Option<VReg>, srcs: Vec<Operand>) -> SsaOp {
            SsaOp::new(0, engine, code, dest, srcs)
        }
        let r = |v| Operand::VReg(v);
        let constant = |dest: VReg, value: i64| {
            let mut o = op(Engine::Load, Opcode::ConstChoice, Some(dest), vec![Operand::Imm(value)]);
            o.produces_constant = Some(value);
            o
        };
        // idx_p = mem[5]; pointer lanes p_t = idx_p + 64 + 8t; data lanes d = p0 ^ p1.
        let (hdr, idx_p) = (VReg::scalar(1), VReg::scalar(2));
        let ks: Vec<VReg> = (0..4).map(|t| VReg::scalar(10 + t)).collect();
        let ps: Vec<VReg> = (0..4).map(|t| VReg::scalar(20 + t)).collect();
        let d = VReg::scalar(30);
        let table = VReg::vector(40);
        // Record index i in 0..3 from an unknown vector & 3; address = idx_p + 2*i (stride 2).
        let (unknown, three, three_s, two, two_s, idx_v) = (
            VReg::vector(50),
            VReg::vector(51),
            VReg::scalar(52),
            VReg::vector(53),
            VReg::scalar(54),
            VReg::vector(55),
        );
        let (i, addr) = (VReg::vector(56), VReg::vector(57));
        let addr_lanes: Vec<VReg> = (0..8).map(|l| VReg::scalar(60 + l)).collect();
        let record = VReg::vector(70);
        let record_lanes: Vec<VReg> = (0..8).map(|l| VReg::scalar(80 + l)).collect();
        let mut ops = vec![constant(hdr, 5), op(Engine::Load, Opcode::Load, Some(idx_p), vec![r(hdr)])];
        for t in 0..4 {
            ops.push(constant(ks[t], 64 + 8 * t as i64));
            ops.push(op(Engine::Alu, Opcode::Add, Some(ps[t]), vec![r(idx_p), r(ks[t])]));
        }
        ops.push(op(Engine::Alu, Opcode::Xor, Some(d), vec![r(ps[0]), r(ps[1])]));
        use crate::types::{MemLocation, MemOffset, MemRegion};
        let block = MemLocation::block(MemRegion::Indices, 0, VLEN as u32);
        let mut setup = op(Engine::Store, Opcode::Vstore, None, vec![r(idx_p), r(table)]);
        setup.mem_loc = Some(block);
        ops.push(setup);
        ops.extend([
            op(Engine::Load, Opcode::Vload, Some(unknown), vec![r(idx_p)]),
            constant(three_s, 3),
            op(Engine::Valu, Opcode::Vbroadcast, Some(three), vec![r(three_s)]),
            constant(two_s, 2),
            op(Engine::Valu, Opcode::Vbroadcast, Some(two), vec![r(two_s)]),
            op(Engine::Valu, Opcode::Vbroadcast, Some(idx_v), vec![r(idx_p)]),
            op(Engine::Valu, Opcode::And, Some(i), vec![r(unknown), r(three)]),
            op(Engine::Valu, Opcode::MultiplyAdd, Some(addr), vec![r(i), r(two), r(idx_v)]),
            op(Engine::Load, Opcode::Vload, Some(record), vec![r(addr_lanes[0])]),
        ]);
        let record_at = ops.len() - 1;
        ops[record_at].mem_loc = Some(MemLocation {
            region: MemRegion::Indices,
            offset: MemOffset::Range { lo: 0, hi: 7 },
            width: VLEN as u32,
        });
        let mut groups: HashMap<VReg, Vec<VReg>> = HashMap::new();
        groups.insert(table, vec![ps[0], d, ps[1], d, ps[2], d, ps[3], d]);
        groups.insert(addr, addr_lanes.clone());
        groups.insert(record, record_lanes.clone());
        let layout = MemoryLayout::problem_with_tree(2047, 256);

        let graph = SsaGraph::new(&ops, &groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        let pointer = bounds.reg(record_lanes[0]).expect("pointer lane is bounded");
        assert_eq!((pointer.base, pointer.lo, pointer.hi, pointer.step), ([0, 1, 0], 64, 88, 8));
        assert!(bounds.reg(record_lanes[1]).is_none(), "a data lane stays unbounded");
        assert!(bounds.loaded_fields_difference(record_at, 0, 1, None).is_none());

        // A four-record table whose second field is exactly first + 4 on
        // every row. Comparing only the two independent hulls would lose the
        // record correlation and could not prove this relationship.
        let mut related = ops.clone();
        let four = VReg::scalar(100);
        let plus: Vec<_> = (0..4).map(|t| VReg::scalar(101 + t)).collect();
        let insert = related.iter().position(|o| o.opcode == Opcode::Vstore).unwrap();
        related.insert(insert, constant(four, 4));
        for t in 0..4 {
            related.insert(insert + 1 + t, op(Engine::Alu, Opcode::Add, Some(plus[t]), vec![r(ps[t]), r(four)]));
        }
        for (id, item) in related.iter_mut().enumerate() {
            item.id = id;
            if item.opcode == Opcode::ConstChoice {
                item.const_alternatives = Some(vec![ConstEncoding::Load]);
            } else if item.dest == Some(idx_p) {
                item.mem_loc = Some(MemLocation::word(MemRegion::Header, 5));
            } else if item.dest == Some(unknown) {
                item.mem_loc = Some(block);
            }
        }
        crate::kernel_builder::memory_deps::materialize_memory_dependencies(&mut related).unwrap();
        let mut related_groups = groups.clone();
        related_groups.insert(table, vec![ps[0], plus[0], ps[1], plus[1], ps[2], plus[2], ps[3], plus[3]]);
        let related_record = related.iter().position(|o| o.dest == Some(record)).unwrap();
        let graph = SsaGraph::new(&related, &related_groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        let zero = Some(VReg::scalar(0));
        assert_eq!(bounds.loaded_fields_difference(related_record, 0, 1, zero), Some(4));
        assert_eq!(bounds.loaded_fields_difference(related_record, 1, 0, zero), Some(u32::MAX - 3));
        assert!(bounds.loaded_fields_difference(related_record, 0, VLEN, zero).is_none());
        assert!(bounds.loaded_fields_difference(insert + 5, 0, 1, zero).is_none());
        assert!(bounds.loaded_fields_difference(related_record, 0, 1, None).is_none());
        let mut unordered = related.clone();
        unordered[related_record].mem_deps.clear();
        let graph = SsaGraph::new(&unordered, &related_groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert!(bounds.loaded_fields_difference(related_record, 0, 1, zero).is_none());
        let mut remote_unordered = related.clone();
        let source_load = remote_unordered.iter_mut().find(|op| op.dest == Some(unknown)).unwrap();
        source_load.mem_deps.clear();
        let graph = SsaGraph::new(&remote_unordered, &related_groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert!(bounds.loaded_fields_difference(related_record, 0, 1, zero).is_none());
        let mut forged = related.clone();
        let bad_constant = forged.iter_mut().find(|op| op.dest == Some(four)).unwrap();
        bad_constant.const_alternatives.as_mut().unwrap().push(ConstEncoding::Add { a_value: 3, b_value: 3 });
        let graph = SsaGraph::new(&forged, &related_groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert!(bounds.loaded_fields_difference(related_record, 0, 1, zero).is_none());
        // One nonmatching row must refuse rather than extrapolate from a sample.
        let mut bad_groups = related_groups.clone();
        bad_groups.insert(table, vec![ps[0], plus[0], ps[1], plus[1], ps[2], plus[0], ps[3], plus[3]]);
        let graph = SsaGraph::new(&related, &bad_groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert!(bounds.loaded_fields_difference(related_record, 0, 1, zero).is_none());
        let mut overwritten = related.clone();
        let mut write = op(Engine::Store, Opcode::Store, None, vec![r(idx_p), r(d)]);
        write.id = related.len();
        write.mem_loc = Some(MemLocation::word(MemRegion::Indices, 0));
        overwritten.insert(related_record, write);
        crate::kernel_builder::memory_deps::materialize_memory_dependencies(&mut overwritten).unwrap();
        let graph = SsaGraph::new(&overwritten, &related_groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert!(bounds.loaded_fields_difference(related_record + 1, 0, 1, zero).is_none());

        // Without the setup store the table words hold input data: refuse.
        let setup_at = ops.iter().position(|o| o.opcode == Opcode::Vstore).unwrap();
        let mut unwritten = ops.clone();
        unwritten.remove(setup_at);
        let graph = SsaGraph::new(&unwritten, &groups);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert!(bounds.reg(record_lanes[0]).is_none(), "no covering store: input data could be read");

        let bound_of = |ops: &[SsaOp]| {
            let graph = SsaGraph::new(ops, &groups);
            let facts = ValueFacts::compute(&graph, None, &layout, &[]);
            AddressBounds::compute(&graph, &facts, &layout).reg(record_lanes[0])
        };
        // A store after the load that hits its words: bounded only if a memory edge orders it,
        // i.e. its annotation may alias the load's.
        let late = |loc: MemLocation| {
            let mut store = op(Engine::Store, Opcode::Store, None, vec![r(idx_p), r(d)]);
            store.mem_loc = Some(loc);
            let mut late = ops.clone();
            late.push(store);
            late
        };
        assert!(bound_of(&late(MemLocation::word(MemRegion::Indices, 0))).is_some(), "ordered after the load");
        assert!(
            bound_of(&late(MemLocation::word(MemRegion::Values, 0))).is_none(),
            "a store after the load whose annotation does not alias may run before it"
        );
        // An overwriting store before the load with an unbounded value at a pointer word.
        let mut overwrite = ops.clone();
        let mut store = op(Engine::Store, Opcode::Store, None, vec![r(idx_p), r(d)]);
        store.mem_loc = Some(MemLocation::word(MemRegion::Indices, 0));
        overwrite.insert(record_at, store);
        assert!(bound_of(&overwrite).is_none(), "an unbounded value overwrites a pointer word");
        // A store before the load whose address is not proven: it may hit any word.
        let mut unknown_address = ops.clone();
        let (wild, somewhere) = (VReg::scalar(90), VReg::scalar(91));
        // An input word nothing wrote: its value (used as an address) is unbounded.
        unknown_address.insert(record_at, constant(somewhere, 3000));
        unknown_address.insert(record_at + 1, op(Engine::Load, Opcode::Load, Some(wild), vec![r(somewhere)]));
        let record_at = record_at + 1;
        let mut store = op(Engine::Store, Opcode::Store, None, vec![r(wild), r(ps[0])]);
        store.mem_loc = Some(MemLocation::word(MemRegion::Indices, 0));
        unknown_address.insert(record_at + 1, store);
        assert!(bound_of(&unknown_address).is_none(), "a store with an unproven address");
    }
}
