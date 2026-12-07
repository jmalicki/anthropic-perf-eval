//! Conservative affine intervals for array addresses, including vector lane reads.

use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::ops::Range;

use super::graph::SsaGraph;
use super::values::{reserved_zero_vector_equality, Address, MemoryLayout, ValueFacts};
use crate::types::{Engine, MemEdgeKind, Opcode, Operand, SsaOp, VReg, VLEN};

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

    /// Scale by each possible word of a small strided factor. Restricting
    /// enumeration limits analysis work; unknown products stay unproved.
    fn product(self, rhs: Self) -> Option<Self> {
        if let Some(factor) = self.point() {
            return rhs.scale(factor);
        }
        if let Some(factor) = rhs.point() {
            return self.scale(factor);
        }
        if self.base != [0; 3] || rhs.base != [0; 3] {
            return None;
        }
        let (factors, other) = self.words(0, 8).map(|v| (v, rhs)).or_else(|| rhs.words(0, 8).map(|v| (v, self)))?;
        let mut iter = factors.into_iter();
        let first = other.scale(iter.next()?)?;
        iter.try_fold(first, |hull, factor| hull.union(other.scale(factor)?))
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

    /// Enumerate an interval's possible machine values, including non-address integers.
    pub(super) fn machine_words(self, layout: &MemoryLayout, header: i64, limit: usize) -> Option<Vec<u32>> {
        let index = header + layout.n_nodes?;
        let origin = self
            .base
            .into_iter()
            .zip([header, index, index + layout.batch_size])
            .map(|(coefficient, address)| i128::from(coefficient) * i128::from(address))
            .sum::<i128>();
        Some(self.words(0, limit)?.into_iter().map(|offset| (origin + i128::from(offset)) as u32).collect())
    }

    /// Whether this bound's lane can touch a physical word on one layout.
    /// The caller must first bound the whole memory operation.
    pub(super) fn may_read_word(self, layout: &MemoryLayout, header: i64, lane: i64, word: i64) -> bool {
        let Some(span) = self.physical_access(layout, lane + 1, &[header]) else {
            return true;
        };
        let offset = word - span.start - lane;
        let step = self.stride();
        let in_range = offset >= 0 && word < span.end;
        in_range && if step == 0 { offset == 0 } else { offset % step == 0 }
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
        let first = i128::from(self.lo);
        let step = i128::from(step);
        let count = (i128::from(self.hi) - first) / step + 1;
        if count > limit as i128 {
            return None;
        }
        (0..count).map(|t| i64::try_from(first + i128::from(lane) + t * step).ok()).collect()
    }
}

pub(super) struct AddressBounds<'a> {
    graph: &'a SsaGraph<'a>,
    facts: &'a ValueFacts,
    layout: &'a MemoryLayout,
    bounds: Vec<Option<Bound>>,
    /// Stored-pointer bounds of load lanes, computed on demand: (load op, lane) -> bound.
    loaded: RefCell<HashMap<(usize, i64), Option<Bound>>>,
}

/// Largest word set a strided access may name before the stored-pointer bound gives up.
const WORD_LIMIT: usize = 4096;
const PAIRED_ROW_LIMIT: usize = 256;

/// Strides (record widths) for which the stored-pointer bound is Z3-checked
/// (verification/rewrites.py `STORED_POINTER_STRIDES`, R37-lane-class); 0 is an exact address. A symbolic stride timed out in Z3, so the analysis asserts membership here.
const PROVED_STRIDES: [i64; 8] = [0, 1, 2, 3, 4, 5, 7, 8];

/// A single exact machine word relative to the named header pointers.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub(super) struct ExactWord([i64; 3], u32);

impl ExactWord {
    pub(super) fn plus(self, offset: u32) -> Self {
        Self(self.0, self.1.wrapping_add(offset))
    }
}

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
                if let Some(bound) = self.vector_select_lane(vector, lane, 4) {
                    return Some(bound);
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

    /// Track the selected lane of an address vector. The complete vector hull
    /// can fill the gap between a bank and sink, even though this lane picks
    /// just its own word in either backing.
    fn vector_select_lane(&self, vector: VReg, lane: usize, depth: usize) -> Option<Bound> {
        if depth == 0 {
            return None;
        }
        let def = self.graph.def_op(vector)?;
        if !valid_operand_kinds(def) || def.opcode != Opcode::Vselect {
            return None;
        }
        let [_, yes, no] = def.srcs.as_slice() else { return None };
        let arm = |source: &Operand| {
            let value = source.as_vreg()?;
            // On a decomposed vector, only use a lane with its own definition.
            // An alias of a whole vector would otherwise re-enter this query.
            let scalar = self.graph.group_lanes(value).and_then(|lanes| lanes.get(lane));
            if let Some(&scalar) = scalar.filter(|&&reg| self.graph.def_index(reg).is_some()) {
                return self.reg(scalar);
            }
            self.vector_select_lane(value, lane, depth - 1).or_else(|| self.reg(value))
        };
        arm(yes)?.union(arm(no)?)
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
        let wanted: BTreeSet<i64> = address.words(lane, WORD_LIMIT)?.into_iter().collect();
        let mut hull = None;
        self.visit_load_words(index, address, &wanted, false, |_, stored| {
            hull = Some(match hull {
                Some(previous) => Bound::union(previous, stored)?,
                None => stored,
            });
            Some(())
        })?;
        hull
    }

    /// Resolve each candidate word independently, retaining its row identity.
    fn visit_load_words(
        &self,
        index: usize,
        address: Bound,
        wanted: &BTreeSet<i64>,
        use_dependencies: bool,
        mut visit: impl FnMut(i64, Bound) -> Option<()>,
    ) -> Option<()> {
        let load = &self.graph.ops[index];
        // The Z3 check assumes no wraparound: every word the load can read is in the image
        // on every admitted header layout.
        if !PROVED_STRIDES.contains(&address.stride())
            || address.physical_access(self.layout, VLEN as i64, &[7, 8]).is_none()
        {
            return None;
        }
        let mut covered = BTreeSet::new();
        // Every store of the program, before or after the load in program order. The bound is
        // a statement about program order (R37); a legal schedule keeps it only when each store
        // that can hit the loaded words is ordered against the load by a memory edge, i.e. its
        // annotation may alias the load's. A store whose words cannot be proven separate and
        // whose annotation does not alias refuses the bound.
        let ordered = |store: &SsaOp, before: bool| {
            store.mem_loc.zip(load.mem_loc).is_some_and(|(s, l)| s.may_alias(&l))
                || use_dependencies
                    && if before {
                        load.mem_deps.contains(&(store.id, MemEdgeKind::Raw))
                    } else {
                        store.mem_deps.contains(&(load.id, MemEdgeKind::War))
                    }
        };
        for (position, store) in self.graph.ops.iter().enumerate() {
            if !store.writes_memory() || position == index {
                continue;
            }
            if !valid_operand_kinds(store) {
                return None;
            }
            let before = position < index;
            if use_dependencies && !before && ordered(store, before) {
                continue;
            }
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
            if lanes.is_some_and(|lanes| lanes.len() != VLEN || !lanes.iter().all(VReg::is_scalar)) {
                return None;
            }
            for j in 0..width {
                let touched = target.words(j, WORD_LIMIT)?;
                let mut hits = touched.into_iter().filter(|w| wanted.contains(w)).peekable();
                if hits.peek().is_none() {
                    continue;
                }
                if !ordered(store, before) {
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
                for word in hits {
                    if target.stride() == 0 {
                        covered.insert(word);
                    }
                    visit(word, stored)?;
                }
            }
        }
        covered.is_superset(wanted).then_some(())
    }

    /// Prove `right - left` (wrapping machine arithmetic) for two fields of
    /// the same VLOAD. Enumerate the finite row-base overapproximation, never
    /// pair marginal hulls, and require exact values under the same alias and
    /// layout assumptions for both fields of every row.
    pub(super) fn loaded_field_displacement(&self, packet: usize, left: usize, right: usize) -> Option<i32> {
        let op = self.graph.ops.get(packet)?;
        if (op.engine, op.opcode) != (Engine::Load, Opcode::Vload)
            || !valid_operand_kinds(op)
            || left == right
            || left >= VLEN
            || right >= VLEN
        {
            return None;
        }
        let dest = op.dest?;
        if self.graph.is_redefined(dest) {
            return None;
        }
        let address = self.reg(op.srcs.first()?.as_vreg()?)?;
        let rows = address.words(0, PAIRED_ROW_LIMIT)?;
        let pairs = rows
            .into_iter()
            .map(|row| Some((row.checked_add(left as i64)?, row.checked_add(right as i64)?)))
            .collect::<Option<Vec<_>>>()?;
        let wanted = pairs.iter().flat_map(|&(a, b)| [a, b]).collect();
        // Explicit dependency IDs can supplement missing annotations in
        // scheduled SSA. Require a straight-line graph with unambiguous IDs.
        let mut ids = HashSet::new();
        let zero = self.facts.reserved_zero();
        if !self.graph.redefined().is_empty()
            || zero.is_some_and(|reg| self.graph.def_index(reg).is_some() || self.graph.element_of(reg).is_some())
            || self.graph.ops.iter().any(|op| {
                !ids.insert(op.id)
                    || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Pause)
                    || !(valid_operand_kinds(op) || reserved_zero_vector_equality(op, zero))
            })
        {
            return None;
        }
        let mut words = HashMap::new();
        self.visit_load_words(packet, address, &wanted, true, |word, stored| {
            let cell = words.entry(word).or_insert(stored);
            *cell = cell.union(stored)?;
            Some(())
        })?;
        let mut result = None;
        for (a, b) in pairs {
            let a = words.get(&a)?;
            let b = words.get(&b)?;
            if a.lo != a.hi || b.lo != b.hi || a.base != b.base {
                return None;
            }
            let delta = (b.lo as i32).wrapping_sub(a.lo as i32);
            if result.is_some_and(|prior| prior != delta) {
                return None;
            }
            result = Some(delta);
        }
        result
    }

    /// Exact values of a supplied vector, retaining lane identity for a
    /// contiguous load. The stored-word proof checks both header ABIs and
    /// requires order against every potentially overlapping store.
    pub(super) fn exact_vector_words(&self, value: VReg) -> Option<[ExactWord; VLEN]> {
        let exact = |bound: Bound| (bound.lo == bound.hi).then_some(ExactWord(bound.base, bound.lo as u32));
        let index = self.graph.def_index(value)?;
        let op = &self.graph.ops[index];
        if op.engine == Engine::Load && op.opcode == Opcode::Vload {
            let mut words = [ExactWord([0; 3], 0); VLEN];
            for (lane, word) in words.iter_mut().enumerate() {
                *word = exact(self.compute_load_lane(index, lane as i64)?)?;
            }
            return Some(words);
        }
        let bound = if let (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(source)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        {
            self.reg(*source).or_else(|| {
                // The forward analysis may have encountered the load while a
                // later store address was still uncomputed. Retry against the
                // completed address map without reusing that failed lookup.
                if let Some(load) = self.graph.def_index(*source) {
                    (self.graph.ops[load].opcode == Opcode::Load).then(|| self.compute_load_lane(load, 0)).flatten()
                } else {
                    let (packet, lane) = self.graph.element_of(*source)?;
                    let load = self.graph.def_index(packet)?;
                    (self.graph.ops[load].opcode == Opcode::Vload)
                        .then(|| self.compute_load_lane(load, lane as i64))
                        .flatten()
                }
            })?
        } else {
            self.reg(value)?
        };
        Some([exact(bound)?; VLEN])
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

    /// Check that the arithmetic encoding yields the declared arms when the predicate is a bit.
    pub(super) fn select_choice_arms_valid(&self, op: &SsaOp) -> bool {
        let [_, Operand::VReg(yes), Operand::VReg(no)] = op.srcs.as_slice() else {
            return false;
        };
        if let Some(delta) = op.delta_vreg {
            self.graph.def_op(*yes).is_some_and(|sum| {
                sum.engine == Engine::Valu
                    && sum.opcode == Opcode::Add
                    && (sum.srcs == [Operand::VReg(*no), Operand::VReg(delta)]
                        || sum.srcs == [Operand::VReg(delta), Operand::VReg(*no)])
            })
        } else {
            op.needs_subtraction || self.reg(*no).and_then(Bound::point) == Some(0)
        }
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
            // A plain LOAD literal has only this machine encoding. Some late
            // transforms leave it untagged because no ConstChoice names it.
            (Engine::Load, Opcode::Const, [Operand::Imm(word)]) if valid_operand_kinds(op) => {
                Some(Bound::integer(*word))
            }
            (Engine::Flow, Opcode::AddImm, [base, Operand::Imm(step)]) => operand(base)?.add(Bound::integer(*step)),
            (Engine::Valu, Opcode::Vbroadcast, [src]) => operand(src),
            (Engine::Valu, Opcode::MultiplyAdd, [a, b, c]) => operand(a)?.product(operand(b)?)?.add(operand(c)?),
            (Engine::Flow, Opcode::Select | Opcode::Vselect, [_, a, b]) => operand(a)?.union(operand(b)?),
            (Engine::Flow, Opcode::SelectChoice, [pred, yes, no]) if valid_operand_kinds(op) => {
                // Price the actual VSELECT and the precomputed-delta FMA.
                // No equality between the nominal true arm and base + delta
                // or Boolean range on the condition is assumed here.
                let delta = op.delta_vreg.filter(|v| v.is_vector())?;
                let no = operand(no)?;
                let fma = operand(pred)?.product(self.reg(delta)?)?.add(no)?;
                no.union(operand(yes)?)?.union(fma)
            }
            (Engine::Alu | Engine::Valu, code, [a, b]) => match code {
                Opcode::Eq | Opcode::Lt => Some(Bound { base: [0; 3], lo: 0, hi: 1, step: 1 }),
                Opcode::And => {
                    let mask =
                        [a, b].iter().filter_map(|src| operand(src)?.point()).filter(|&value| value >= 0).min()?;
                    Some(Bound { base: [0; 3], lo: 0, hi: mask, step: 1 })
                }
                Opcode::Or => {
                    // With the sign bit set, OR can only increase the signed
                    // word, up to -1, regardless of the other operand.
                    let mask = [a, b].iter().filter_map(|src| operand(src)?.point()).filter(|&m| m < 0).max()?;
                    Some(Bound { base: [0; 3], lo: mask, hi: -1, step: 1 })
                }
                Opcode::Add => operand(a)?.add(operand(b)?),
                Opcode::Sub => operand(a)?.add(operand(b)?.scale(-1)?),
                Opcode::Mul => operand(a)?.product(operand(b)?),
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
    fn untagged_plain_immediate_has_an_exact_address_bound() {
        let plain = VReg::scalar(1);
        let choice = VReg::scalar(2);
        let imm = || vec![Operand::Imm(4_294_967_292)];
        let ops = [
            SsaOp::new(0, Engine::Load, Opcode::Const, Some(plain), imm()),
            SsaOp::new(1, Engine::Load, Opcode::ConstChoice, Some(choice), imm()),
        ];
        let groups = HashMap::new();
        let graph = SsaGraph::new(&ops, &groups);
        let layout = MemoryLayout::problem_with_tree(2047, 256);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert_eq!(bounds.reg(plain).and_then(Bound::point), Some(-4));
        assert!(bounds.reg(choice).is_none());
    }

    #[test]
    fn routed_address_lane_is_not_the_hull_of_both_packs() {
        let bank = VReg::vector(1);
        let sink = VReg::vector(2);
        let routed = VReg::vector(3);
        let predicate = VReg::vector(4);
        let groups: HashMap<_, Vec<_>> = [bank, sink, routed]
            .into_iter()
            .map(|v| (v, (0..VLEN as u32).map(|lane| VReg::scalar(v.id * VLEN as u32 + lane)).collect()))
            .collect();
        let mut ops = Vec::new();
        for (vector, first) in [(bank, 12), (sink, 44)] {
            for (lane, &dest) in groups[&vector].iter().enumerate() {
                ops.push(SsaOp::new(
                    ops.len(),
                    Engine::Load,
                    Opcode::Const,
                    Some(dest),
                    vec![Operand::Imm(first + lane as i64)],
                ));
            }
        }
        ops.push(SsaOp::new(
            ops.len(),
            Engine::Flow,
            Opcode::Vselect,
            Some(routed),
            [predicate, bank, sink].into_iter().map(Operand::VReg).collect(),
        ));
        let graph = SsaGraph::new(&ops, &groups);
        let layout = MemoryLayout::problem_with_tree(2047, 256);
        let facts = ValueFacts::compute(&graph, None, &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        assert_eq!(bounds.reg(groups[&routed][3]).unwrap().words(0, 2), Some(vec![15, 47]));
        assert!(bounds.reg(routed).unwrap().words(0, 2).is_none());

        for arity in 0..3 {
            let mut malformed = ops.clone();
            malformed.last_mut().unwrap().srcs.truncate(arity);
            let graph = SsaGraph::new(&malformed, &groups);
            let facts = ValueFacts::compute(&graph, None, &layout, &[]);
            let bounds = AddressBounds::compute(&graph, &facts, &layout);
            assert!(bounds.reg(groups[&routed][3]).is_none());
        }
    }

    #[test]
    fn wide_integer_hulls_cannot_overflow_finite_word_enumeration() {
        let bit = Bound { base: [0; 3], lo: 0, hi: 1, step: 1 };
        let mut hull = bit;
        for _ in 0..62 {
            hull = hull.add(hull).unwrap().add(bit).unwrap();
        }
        hull = hull.union(Bound::integer(-1)).unwrap();
        assert_eq!((hull.lo, hull.hi), (-1, i64::MAX));
        assert!(hull.words(0, 8).is_none());
        assert!(hull.product(bit).is_none());
        let end = Bound { lo: i64::MAX - 1, hi: i64::MAX, ..bit };
        assert_eq!(end.words(0, 2).unwrap(), [i64::MAX - 1, i64::MAX]);
        assert!(end.words(1, 2).is_none());
    }

    #[test]
    fn select_range_covers_both_encodings_and_a_masked_multiplier() {
        let layout = MemoryLayout::problem_with_tree(31, 8);
        let mut ops = Vec::new();
        for (id, value) in [(1, -2), (2, 1), (3, -56), (4, 56), (5, 112)] {
            let mut op =
                SsaOp::new(ops.len(), Engine::Load, Opcode::Const, Some(VReg::scalar(id)), vec![Operand::Imm(value)]);
            op.produces_constant = Some(value);
            ops.push(op);
            ops.push(SsaOp::new(
                ops.len(),
                Engine::Valu,
                Opcode::Vbroadcast,
                Some(VReg::vector(id + 10)),
                vec![Operand::VReg(VReg::scalar(id))],
            ));
        }
        let op = |id, engine, code, args: &[u32]| {
            SsaOp::new(
                id as usize,
                engine,
                code,
                Some(VReg::vector(id)),
                args.iter().map(|&v| Operand::VReg(VReg::vector(v))).collect(),
            )
        };
        ops.push(op(20, Engine::Valu, Opcode::Or, &[11, 90]));
        ops.push(op(21, Engine::Valu, Opcode::And, &[12, 91]));
        let mut select = op(22, Engine::Flow, Opcode::SelectChoice, &[21, 14, 13]);
        select.delta_vreg = Some(VReg::vector(15));
        ops.push(select);
        ops.push(op(23, Engine::Valu, Opcode::Mul, &[20, 22]));
        let groups = HashMap::new();
        let inspect = |ops: &[SsaOp], dest| {
            let graph = SsaGraph::new(ops, &groups);
            let facts = ValueFacts::compute(&graph, None, &layout, &[]);
            let b = AddressBounds::compute(&graph, &facts, &layout).reg(VReg::vector(dest)).unwrap();
            (b.lo, b.hi, b.stride())
        };
        assert_eq!(inspect(&ops, 20), (-2, -1, 1));
        assert_eq!(inspect(&ops, 22), (-56, 56, 112));
        assert_eq!(inspect(&ops, 23), (-112, 112, 56));
        // A non-Boolean predicate and an inconsistent precomputed delta must
        // widen the bound to cover the actual FMA, even if FLOW ignores both.
        let select = ops.iter_mut().find(|o| o.opcode == Opcode::SelectChoice).unwrap();
        select.srcs[0] = Operand::VReg(VReg::vector(14));
        select.delta_vreg = Some(VReg::vector(14));
        assert_eq!(inspect(&ops, 22), (-56, 3080, 112));
    }

    #[test]
    #[ignore = "requires a scheduled SSA JSON export in NATIVE_VLOAD_FIELD_PAIR_SSA"]
    fn native_export_uniform_field_scan() {
        use serde_json::Value;
        fn reg(id: u64, vector: bool) -> VReg {
            let id = u32::try_from(id).unwrap();
            if vector {
                VReg::vector(id)
            } else {
                VReg::scalar(id)
            }
        }
        fn dest(name: &str) -> VReg {
            let (id, width) = name.strip_prefix('v').unwrap().split_once('_').unwrap();
            reg(id.parse().unwrap(), width == "v")
        }
        let raw: Value =
            serde_json::from_slice(&std::fs::read(std::env::var_os("NATIVE_VLOAD_FIELD_PAIR_SSA").unwrap()).unwrap())
                .unwrap();
        let original = raw["ssa_ops"].as_array().unwrap();
        let lowered_constants: HashMap<_, _> = raw["ops"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|op| Some((op["from_const_choice"].as_u64()?, op)))
            .collect();
        assert_eq!(lowered_constants.len(), original.iter().filter(|op| op["opcode"] == "const_choice").count());
        assert_eq!(raw["vreg_to_addr"]["VReg { id: 0, width: Scalar }"], 0);
        assert!(raw["ops"]
            .as_array()
            .unwrap()
            .iter()
            .all(|op| !op["writes"].as_array().is_some_and(|words| words.iter().any(|w| w == 0))));
        let mut ops = Vec::with_capacity(original.len());
        for row in original {
            let engine = Engine::from_str(row["engine"].as_str().unwrap()).unwrap();
            let opcode = match row["opcode"].as_str().unwrap() {
                "demanded_packet_select" => Opcode::DemandedPacketSelect,
                name => Opcode::from_str(name).unwrap(),
            };
            let srcs = row["srcs"]
                .as_array()
                .unwrap()
                .iter()
                .map(|src| {
                    if let Some(literal) = src["Imm"].as_i64() {
                        Operand::Imm(literal)
                    } else {
                        let raw = &src["VReg"];
                        Operand::VReg(reg(raw["id"].as_u64().unwrap(), raw["width"] == "vector"))
                    }
                })
                .collect();
            let id = row["id"].as_u64().unwrap();
            let destination = row["dest"].as_str().map(dest);
            let mut op = SsaOp::new(id as usize, engine, opcode, destination, srcs);
            if let (Opcode::Const | Opcode::ConstChoice, [Operand::Imm(n)]) = (opcode, op.srcs.as_slice()) {
                if opcode == Opcode::ConstChoice {
                    // Audit the encoding actually lowered in this archive. The analysis
                    // does not infer a constant from an unchecked menu annotation.
                    let lowering = lowered_constants[&id];
                    let slot: Vec<_> =
                        lowering["slot"].as_array().unwrap().iter().map(|item| item.as_str().unwrap()).collect();
                    let destination = destination.unwrap();
                    assert!(destination.is_scalar());
                    let physical = raw["vreg_to_addr"][format!("VReg {{ id: {}, width: Scalar }}", destination.id)]
                        .as_u64()
                        .unwrap();
                    let (target, literal) = match slot.as_slice() {
                        ["const", target, literal] | ["add_imm", target, "0", literal] => (target, literal),
                        _ => panic!("unexpected physical constant encoding: {slot:?}"),
                    };
                    assert_eq!(target.parse::<u64>().unwrap(), physical);
                    assert_eq!(literal.parse::<i64>().unwrap() as u32, *n as u32);
                    op.opcode = Opcode::Const;
                }
                op.produces_constant = Some(*n);
            }
            // The JSON omits locations, but the actual entry header read
            // names the immutable zero address before any store.
            if opcode == Opcode::Vload
                && op.srcs.as_slice() == [Operand::VReg(VReg::scalar(0))]
                && !ops.iter().any(SsaOp::writes_memory)
            {
                op.mem_loc = Some(crate::types::MemLocation::block(crate::types::MemRegion::Header, 0, VLEN as u32));
            }
            for edge in row["mem_deps"].as_array().into_iter().flatten() {
                let kind = match edge["kind"].as_str().unwrap() {
                    "raw" => MemEdgeKind::Raw,
                    "war" => MemEdgeKind::War,
                    "waw" => MemEdgeKind::Waw,
                    _ => panic!("unsupported exported memory edge"),
                };
                assert_eq!(edge["latency"].as_u64().unwrap(), kind.latency() as u64);
                op.mem_deps.push((edge["source"].as_u64().unwrap() as usize, kind));
            }
            ops.push(op);
        }
        let groups = raw["vector_group_lanes"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(id, lanes)| {
                (
                    reg(id.parse().unwrap(), true),
                    lanes.as_array().unwrap().iter().map(|id| reg(id.as_u64().unwrap(), false)).collect(),
                )
            })
            .collect();
        let graph = SsaGraph::new(&ops, &groups);
        let layout = MemoryLayout::problem_with_tree(2047, 256);
        let facts = ValueFacts::compute(&graph, Some(VReg::scalar(0)), &layout, &[]);
        let bounds = AddressBounds::compute(&graph, &facts, &layout);
        let mut result = Vec::new();
        let mut misses = Vec::new();
        for (index, item) in original.iter().enumerate() {
            if ops[index].opcode == Opcode::Vload
                && item["source_info"]["round"] == 5
                && item["source_info"]["phase"] == "tree_access"
            {
                match bounds.loaded_field_displacement(index, 3, 4) {
                    Some(delta) => result.push((ops[index].id, delta)),
                    None => misses.push((
                        ops[index].id,
                        bounds.reg(ops[index].srcs[0].as_vreg().unwrap()).map(|b| (b.base, b.lo, b.hi, b.step)),
                    )),
                }
            }
        }
        eprintln!("matched {} field pairs: {:?}", result.len(), &result[..result.len().min(8)]);
        eprintln!("refused {} field pairs: {:?}", misses.len(), &misses[..misses.len().min(8)]);
        assert_eq!(result.len(), 256);
        assert!(result.iter().all(|&(_, difference)| difference == 6));
        assert!(misses.is_empty());
    }

    #[test]
    fn loaded_field_displacement_preserves_row_identity_and_requires_safe_writes() {
        use crate::types::{MemLocation, MemOffset, MemRegion};

        let layout = MemoryLayout::problem_with_tree(2047, 256);
        let mut ops = Vec::new();
        let mut emit = |engine, opcode, dest, srcs| {
            let index = ops.len();
            ops.push(SsaOp::new(index, engine, opcode, dest, srcs));
            index
        };
        let r = Operand::VReg;
        let i = Operand::Imm;
        let header_tree = VReg::scalar(1);
        let header_indices = VReg::scalar(2);
        let tree = VReg::scalar(3);
        let indices = VReg::scalar(4);
        let one = VReg::scalar(5);
        let two = VReg::scalar(6);
        let unknown = VReg::scalar(7);
        let bit = VReg::scalar(8);
        let step = VReg::scalar(9);
        let address = VReg::scalar(10);
        let overwrite = VReg::scalar(11);
        let disjoint = VReg::scalar(12);
        let payload = [13, 14, 15, 16].map(VReg::scalar);
        let table = VReg::vector(17);
        let packet = VReg::vector(18);
        for (reg, value) in [(header_tree, 4), (header_indices, 5), (one, 1), (two, 2)] {
            emit(Engine::Load, Opcode::Const, Some(reg), vec![i(value)]);
        }
        emit(Engine::Load, Opcode::Load, Some(tree), vec![r(header_tree)]);
        emit(Engine::Load, Opcode::Load, Some(indices), vec![r(header_indices)]);
        for (reg, offset) in payload.into_iter().zip([10, 16, 22, 28]) {
            emit(Engine::Flow, Opcode::AddImm, Some(reg), vec![r(tree), i(offset)]);
        }
        emit(Engine::Load, Opcode::Load, Some(unknown), vec![r(tree)]);
        emit(Engine::Alu, Opcode::And, Some(bit), vec![r(unknown), r(one)]);
        emit(Engine::Alu, Opcode::Mul, Some(step), vec![r(bit), r(two)]);
        emit(Engine::Alu, Opcode::Add, Some(address), vec![r(indices), r(step)]);
        emit(Engine::Flow, Opcode::AddImm, Some(overwrite), vec![r(indices), i(3)]);
        emit(Engine::Flow, Opcode::AddImm, Some(disjoint), vec![r(indices), i(64)]);
        let setup = emit(Engine::Store, Opcode::Vstore, None, vec![r(indices), r(table)]);
        let load = emit(Engine::Load, Opcode::Vload, Some(packet), vec![r(address)]);
        for op in &mut ops {
            if let (Opcode::Const, [Operand::Imm(value)]) = (op.opcode, op.srcs.as_slice()) {
                op.produces_constant = Some(*value);
            }
        }
        ops[setup].mem_loc = Some(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
        ops[load].mem_loc = Some(MemLocation {
            region: MemRegion::Indices,
            offset: MemOffset::Range { lo: 0, hi: 3 },
            width: VLEN as u32,
        });
        let bound = |ops: &[SsaOp], load, fields: [VReg; 4]| {
            let group = fields.into_iter().chain([one; 4]).collect();
            let groups = [(table, group)].into_iter().collect();
            let graph = SsaGraph::new(ops, &groups);
            let facts = ValueFacts::compute(&graph, None, &layout, &[]);
            AddressBounds::compute(&graph, &facts, &layout).loaded_field_displacement(load, 0, 1)
        };
        assert_eq!(bound(&ops, load, payload), Some(6));
        // A scalar register names only one word even when a physical VSTORE
        // instruction would read a consecutive window starting there.
        let mut untyped = ops.clone();
        untyped[setup].srcs[1] = r(one);
        assert_eq!(bound(&untyped, load, payload), None);
        // Left and right marginal hulls are still [10,22] and [16,28].
        assert_eq!(bound(&ops, load, [payload[0], payload[3], payload[2], payload[1]]), None);

        let mut clobber = SsaOp::new(ops.len(), Engine::Store, Opcode::Store, None, vec![r(overwrite), r(one)]);
        clobber.mem_loc = Some(MemLocation::word(MemRegion::Indices, 3));
        let mut overwritten = ops.clone();
        overwritten.insert(load, clobber.clone());
        assert_eq!(bound(&overwritten, load + 1, payload), None);
        let mut late = ops.clone();
        late.push(clobber.clone());
        assert_eq!(bound(&late, load, payload), Some(6));
        clobber.mem_loc = None;
        let mut unordered = ops.clone();
        unordered.push(clobber.clone());
        assert_eq!(bound(&unordered, load, payload), None);
        clobber.srcs[0] = r(disjoint);
        let mut separate = ops.clone();
        separate.push(clobber.clone());
        assert_eq!(bound(&separate, load, payload), Some(6));

        // A store through arbitrary input data could alias every row.
        clobber.srcs[0] = r(unknown);
        let mut unknown_earlier = ops.clone();
        unknown_earlier.insert(load, clobber.clone());
        assert_eq!(bound(&unknown_earlier, load + 1, payload), None);
        clobber.mem_deps.push((ops[load].id, MemEdgeKind::War));
        let mut explicitly_ordered = ops.clone();
        explicitly_ordered.push(clobber);
        assert_eq!(bound(&explicitly_ordered, load, payload), Some(6));

        let mut unwritten = ops.clone();
        unwritten.remove(setup);
        assert_eq!(bound(&unwritten, load - 1, payload), None);
    }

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
