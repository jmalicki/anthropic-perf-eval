//! Borrow physical input/output words between two boundaries of straight-line SSA.
//!
//! This query establishes memory liveness in source order. A client must use the returned
//! physical location for its inserted accesses, keep them within the proposed boundaries,
//! and recompute memory dependencies from sound footprints of *all* accesses before scheduling.
//! A client must also prove its inserted accesses stay inside the window and initialize
//! every temporary word they read. Recompute the analysis after edits.
//! As with other transforms, the supplied problem shape must describe the executing image.

use std::collections::{BTreeSet, HashMap, HashSet};

use std::ops::Range;

use super::super::SsaProgram;
use super::address_bounds::{valid_operand_kinds, AddressBounds};
use super::graph::SsaGraph;
use super::rule::Rejection;
use super::supplied_affine_select::{constant_producers, valid_constant_menus};
use super::values::{reserved_zero_vector_equality, Address, MemoryLayout, ValueFacts};
use crate::types::{ConstEncoding, MemLocation, MemOffset, MemRegion, Opcode, SsaOp, VReg, VLEN};

/// Physical backing and the original store which ends any observable difference in memory.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TemporaryLease {
    /// Bounded words in the original physical array.
    pub backing: MemLocation,
    /// Index in the original ops, independent of op ids and scheduling.
    pub overwrite_index: usize,
}

struct Access {
    index: usize,
    address: Option<Address>,
    physical: Option<Range<i64>>,
    opcode: Opcode,
    footprint: Option<MemLocation>,
    checked_pair: Option<[Range<i64>; 2]>,
    width: i64,
    address_reg: Option<crate::types::VReg>,
    writes: bool,
}

/// Read-only access summary shared by all lease queries against one version of a program.
pub struct TemporaryMemory {
    layout: MemoryLayout,
    accesses: Vec<Access>,
    op_count: usize,
    infer_bounds: bool,
}

impl TemporaryMemory {
    /// Discover addresses from definitions. The header pointer words and array lengths
    /// describe both the upstream and development layouts. Caller supplies their shape.
    pub fn analyze(program: &SsaProgram, n_nodes: usize, batch_size: usize) -> Result<Self, Rejection> {
        Self::analyze_with_bounds(
            &program.ops,
            &program.vector_group_lanes,
            program.zero_vreg,
            n_nodes,
            batch_size,
            false,
        )
    }

    pub(super) fn analyze_bounded(program: &SsaProgram, n_nodes: usize, batch_size: usize) -> Result<Self, Rejection> {
        Self::analyze_with_bounds(
            &program.ops,
            &program.vector_group_lanes,
            program.zero_vreg,
            n_nodes,
            batch_size,
            true,
        )
    }

    /// Recheck that no instruction in the current program can observe a
    /// temporary bank through a pause, trap, or corrupted header pointer.
    pub(super) fn check_totality(
        ops: &[SsaOp],
        groups: &HashMap<VReg, Vec<VReg>>,
        zero: Option<VReg>,
        n_nodes: usize,
        batch_size: usize,
    ) -> Result<Self, Rejection> {
        let memory = Self::analyze_with_bounds(ops, groups, zero, n_nodes, batch_size, true)?;
        let array_start = -memory.layout.n_nodes.unwrap();
        for access in &memory.accesses {
            let Some(physical) = access.physical.as_ref() else {
                return Err(Rejection(format!(
                    "op {} ({}) may access memory out of bounds",
                    ops[access.index].id,
                    access.opcode.as_str()
                )));
            };
            if access.writes && physical.start < array_start {
                return Err(Rejection(format!("op {} may change header pointers", ops[access.index].id)));
            }
        }
        Ok(memory)
    }

    /// For the bank being discarded, check actual possible reads and definite
    /// restores. Trust a staged issue's narrower footprint only when the
    /// caller authenticated its complete routed addresses.
    pub(super) fn check_restored_banks(
        &self,
        ops: &[SsaOp],
        reload: usize,
        backing: [MemLocation; 2],
        checked_routes: &HashSet<usize>,
    ) -> Result<(), Rejection> {
        let spans = backing.map(|location| annotated_span(&self.layout, location));
        let [Some(bank), Some(sink)] = spans else {
            return Err(Rejection("packet bank or sink is not a fixed physical span".into()));
        };
        let spans = [bank, sink];
        let mut dirty: BTreeSet<_> = spans.iter().cloned().flatten().collect();
        for access in &self.accesses {
            let op = &ops[access.index];
            let physical = access.physical.as_ref().ok_or_else(|| Rejection("missing bounded access".into()))?;
            if !checked_routes.contains(&access.index)
                && backing.iter().zip(&spans).any(|(&region, span)| !self.checked_footprint(access, region, span))
            {
                return Err(Rejection(format!("op {} has an unauthenticated packet bank footprint", op.id)));
            }
            if access.index <= reload || dirty.range(physical.clone()).next().is_none() {
                continue;
            }
            if !access.writes {
                return Err(Rejection(format!(
                    "op {} can read packet bank or sink before definite restoration",
                    op.id
                )));
            }
            if physical.end - physical.start == access.width
                && access
                    .footprint
                    .filter(|loc| matches!(loc.offset, MemOffset::Const(_)))
                    .and_then(|loc| annotated_span(&self.layout, loc))
                    .as_ref()
                    == Some(physical)
            {
                dirty.retain(|offset| !physical.contains(offset));
            }
        }
        if !dirty.is_empty() {
            return Err(Rejection("packet bank or sink lacks a definite physical restore".into()));
        }
        Ok(())
    }

    fn analyze_with_bounds(
        ops: &[SsaOp],
        groups: &HashMap<VReg, Vec<VReg>>,
        zero: Option<VReg>,
        n_nodes: usize,
        batch_size: usize,
        infer_bounds: bool,
    ) -> Result<Self, Rejection> {
        // The larger of the two headers is eight words. Keep every in-array pointer
        // representable under the ISA's 32-bit address arithmetic on either layout.
        if 8 + n_nodes as u128 + 2 * batch_size as u128 > 1u128 << 32 {
            return Err(Rejection("problem arrays exceed the word address space".into()));
        }
        if ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)) {
            return Err(Rejection("temporary memory requires straight-line SSA".into()));
        }
        let graph = SsaGraph::new(ops, groups);
        if infer_bounds {
            if zero.is_some_and(|v| {
                !v.is_scalar()
                    || graph.def_index(v).is_some()
                    || groups.iter().any(|(group, lanes)| *group == v || lanes.contains(&v))
            }) {
                return Err(Rejection("temporary memory requires a genuine reserved zero".into()));
            }
            // A pause or arithmetic trap could expose dirty memory before any
            // covering restore, regardless of the address footprints.
            if let Some(op) =
                ops.iter().find(|op| matches!(op.opcode, Opcode::Pause | Opcode::Div | Opcode::Mod | Opcode::Cdiv))
            {
                return Err(Rejection(format!(
                    "op {} ({}) may stop before a temporary restore",
                    op.id,
                    op.opcode.as_str(),
                )));
            }
            if let Some(op) = ops.iter().find(|op| !valid_operand_kinds(op) && !reserved_zero_vector_equality(op, zero))
            {
                return Err(Rejection(format!(
                    "op {} ({}) does not have supported scratch and literal operands",
                    op.id,
                    op.opcode.as_str(),
                )));
            }
        }
        let layout = MemoryLayout::problem_with_tree(n_nodes, batch_size);
        let facts = ValueFacts::compute(&graph, zero, &layout, &[]);
        let bounds = if infer_bounds {
            // Surgery can add constants and regenerate options from
            // surviving tags. Even a name unused by the original menus
            // might become a supplier, so authenticate every tagged word.
            let invalid_tag = graph.ops.iter().any(|op| {
                op.produces_constant.is_some_and(|tag| {
                    !op.dest.is_some_and(|reg| facts.value(&graph, reg).is_some_and(|word| word as u32 == tag as u32))
                })
            });
            let no_load_encoding = graph.ops.iter().any(|op| {
                op.opcode == Opcode::ConstChoice
                    && !op.const_alternatives.as_ref().is_some_and(|menu| menu.contains(&ConstEncoding::Load))
            });
            if invalid_tag
                || no_load_encoding
                || !valid_constant_menus(&graph, zero, &facts, &constant_producers(&graph), true)
            {
                return Err(Rejection("temporary memory requires authenticated constant encodings".into()));
            }
            Some(AddressBounds::compute(&graph, &facts, &layout))
        } else {
            None
        };
        let mut accesses = Vec::new();
        for (index, op) in ops.iter().enumerate().filter(|(_, op)| op.is_memory_op()) {
            let width = if matches!(op.opcode, Opcode::Vload | Opcode::Vstore) { VLEN as i64 } else { 1 };
            // LoadOffset dereferences the pointer held in the selected scratch lane.
            let address = match op.opcode {
                Opcode::LoadOffset => None,
                _ => op.srcs.first().and_then(|s| s.as_vreg()).and_then(|v| facts.address(&graph, v)),
            };
            let physical = bounds
                .as_ref()
                .and_then(|bounds| {
                    let reg = op.srcs.first()?.as_vreg()?;
                    // LoadOffset selects one source lane. The full union is safe.
                    let bound = bounds.reg(reg)?;
                    if let Some((address, span)) = bound.array_access(&layout, width) {
                        let start = layout.relative_to_indices(address)?;
                        return Some(start..start.checked_add(span)?);
                    }
                    bound.physical_access(&layout, width, &[7, 8])
                })
                .or_else(|| {
                    let address = address.filter(|address| layout.located(*address, width))?;
                    let start = layout.relative_to_indices(address)?;
                    Some(start..start.checked_add(width)?)
                });
            let checked_pair = (|| {
                let loc = op.mem_loc?;
                let MemOffset::Pair { first, second } = loc.offset else { return None };
                let physical = physical.as_ref()?;
                let addr = op.srcs.first()?.as_vreg()?;
                let bound = bounds.as_ref()?.reg(addr)?;
                let windows = [first, second]
                    .map(|start| annotated_span(&layout, MemLocation::block(loc.region, start, loc.width)));
                let [Some(first), Some(second)] = windows else { return None };
                let windows = [first, second];
                let nodes = layout.n_nodes?;
                for header in [7, 8] {
                    // Allow precise sparse footprints without treating their
                    // convex hull as proof that an in-between word is touched.
                    for word in bound.machine_words(&layout, header, 2)? {
                        let start = i64::from(word) - nodes - header;
                        let stop = start.checked_add(width)?;
                        if start < physical.start
                            || stop > physical.end
                            || !windows.iter().any(|window| window.start <= start && stop <= window.end)
                        {
                            return None;
                        }
                    }
                }
                Some(windows)
            })();
            accesses.push(Access {
                index,
                address,
                physical,
                opcode: op.opcode,
                footprint: op.mem_loc,
                checked_pair,
                width,
                address_reg: op.srcs.first().and_then(|s| s.as_vreg()),
                writes: op.writes_memory(),
            });
        }
        Ok(Self { layout, accesses, op_count: ops.len(), infer_bounds })
    }

    /// Verify that a fixed packet may be saved and overwritten between two original ops.
    /// The caller must emit the save and matching restore around every temporary access.
    /// The address supplier, if present, is an original read that every inserted store
    /// already depends on by a mandatory data edge.
    pub(super) fn check_snapshot(
        &self,
        backing: MemLocation,
        address_supplier: Option<usize>,
    ) -> Result<(), Rejection> {
        let MemOffset::Const(offset) = backing.offset else {
            return Err(Rejection("snapshot requires a fixed packet".into()));
        };
        let address = Address { word: self.layout.tree_word, offset };
        let width = i64::from(backing.width);
        if backing.region != MemRegion::Tree || width != VLEN as i64 || !self.layout.located(address, width) {
            return Err(Rejection("snapshot packet exceeds the tree".into()));
        }
        let start =
            self.layout.relative_to_indices(address).ok_or_else(|| Rejection("unbounded tree packet".into()))?;
        let bank = start..start + width;
        let tree_start = -self.layout.n_nodes.unwrap();
        for access in &self.accesses {
            // A possible trap can expose the Tree while staged data is resident.
            let Some(physical) = access.physical.as_ref() else {
                return Err(Rejection(format!("op {} has a possible out-of-bounds memory access", access.index)));
            };
            // A store to any header word can invalidate another proven array address.
            if access.writes && physical.start < tree_start {
                return Err(Rejection(format!("op {} may write outside the problem arrays", access.index)));
            }
            if !access.writes && address_supplier == Some(access.index) {
                continue;
            }
            if !self.checked_footprint(access, backing, &bank) {
                return Err(Rejection(format!(
                    "op {} ({}) has no proven footprint for an access that could overlap the snapshot",
                    access.index,
                    access.opcode.as_str()
                )));
            }
        }
        Ok(())
    }

    /// Find original observers before and after a reversible Tree-relative block.
    #[cfg(all(test, feature = "cpsat"))]
    pub(super) fn reversible_tree(&self, start: i64, site: usize) -> Result<(Vec<usize>, Vec<usize>), String> {
        let nodes = self.layout.n_nodes.ok_or("unknown tree size")?;
        let first = start - nodes;
        let end = first + VLEN as i64;
        let mut earlier = Vec::new();
        let mut later = Vec::new();
        for access in &self.accesses {
            let physical = access.physical.as_ref().ok_or("unproved original access extent")?;
            // ValueFacts interprets standard ABI header pointers. Original stores must not
            // invalidate these facts or introduce a trap before our restore.
            if access.writes && physical.start < -nodes {
                return Err("original might write the input header".into());
            }
            if physical.start < end && first < physical.end {
                if access.index < site {
                    earlier.push(access.index);
                } else {
                    later.push(access.index);
                }
            }
        }
        Ok((earlier, later))
    }

    pub(super) fn has_checked_addresses(&self) -> bool {
        self.infer_bounds
    }

    /// In-range starts of writes which could cover a full vector lease, in physical order.
    pub(super) fn vector_lease_offsets(&self, word: i64, at: usize) -> Vec<i64> {
        let first = self.accesses.partition_point(|a| a.index < at);
        let mut offsets: Vec<_> = self.accesses[first..]
            .iter()
            .filter_map(|access| {
                let address = access.address?;
                (access.writes
                    && access.width == VLEN as i64
                    && address.word == word
                    && self.layout.located(address, access.width))
                .then_some(address.offset)
            })
            .collect();
        offsets.sort_unstable();
        offsets.dedup();
        offsets
    }

    /// An untouched vector in an existing array. The caller must separately
    /// show that its final contents are disposable.
    #[cfg(feature = "cpsat")]
    pub(super) fn unused_vector_offset(&self, word: i64) -> Option<i64> {
        if !self.infer_bounds {
            return None;
        }
        let start = self.layout.relative_to_indices(Address { word, offset: 0 })?;
        let ranges: Vec<_> = self.accesses.iter().map(|access| access.physical.as_ref()).collect::<Option<_>>()?;
        (0..=self.layout.batch_size - VLEN as i64).find(|offset| {
            let lo = start + offset;
            ranges.iter().all(|span| span.end <= lo || span.start >= lo + VLEN as i64)
        })
    }

    /// Check that the scheduler will serialize every possible access to our
    /// borrowed words. The proven physical footprint, not the annotation,
    /// decides whether an access is disjoint.
    fn checked_footprint(&self, access: &Access, backing: MemLocation, bank: &Range<i64>) -> bool {
        let Some(actual) = &access.physical else {
            return false;
        };
        let first = actual.start.max(bank.start);
        let end = actual.end.min(bank.end);
        if first >= end {
            return true;
        }
        if let Some(windows) = &access.checked_pair {
            return windows.iter().all(|window| window.end <= bank.start || window.start >= bank.end)
                || access.footprint.is_some_and(|footprint| footprint.may_alias(&backing));
        }
        let Some(footprint) = access.footprint else {
            return false;
        };
        annotated_span(&self.layout, footprint)
            .is_some_and(|range| range.start <= first && range.end >= end && footprint.may_alias(&backing))
    }

    /// Verify that a set of existing effects owns an entire disposable Indices span.
    /// The caller checks the final-memory rule, proves the reaching versions within
    /// the span, and may replace those effects without touching the surrounding graph.
    pub(super) fn exclusive_index_staging(
        &self,
        offset: i64,
        width: usize,
        effects: &[usize],
    ) -> Result<(), Rejection> {
        let invalid = || Rejection("staging lease must be entirely backed by Indices".into());
        let width = u32::try_from(width).map_err(|_| invalid())?;
        let end = offset.checked_add(i64::from(width)).ok_or_else(invalid)?;
        if !self.infer_bounds || width == 0 || offset < 0 || end > self.layout.batch_size {
            return Err(invalid());
        }
        let lease = MemLocation::block(MemRegion::Indices, offset, width);
        let bank = offset..end;
        for access in &self.accesses {
            let span = access.physical.as_ref().ok_or_else(|| {
                Rejection(format!("memory op {} has no physical bound for the staging lease", access.index))
            })?;
            // Header-derived bounds assume the pointer words still hold their entry values.
            if access.writes && span.start < -self.layout.n_nodes.unwrap() {
                return Err(Rejection(format!("memory op {} may write the header", access.index)));
            }
            if effects.contains(&access.index) {
                let exact = span.end - span.start == access.width
                    && access.footprint
                        == Some(MemLocation::block(MemRegion::Indices, span.start, access.width as u32));
                if !exact || span.start < offset || span.end > end || !self.checked_footprint(access, lease, &bank) {
                    return Err(Rejection(format!("staging op {} lacks its claimed fixed footprint", access.index)));
                }
            } else if (span.start < end && offset < span.end)
                || access.footprint.is_none_or(|loc| loc.may_alias(&lease))
            {
                return Err(Rejection(format!("memory op {} may observe or change the staging lease", access.index)));
            }
        }
        Ok(())
    }

    /// Proposed first write occurs immediately before original op `active.start`, and the
    /// last temp access immediately before `active.end`. Equal boundaries put the entire
    /// temp use between two original ops. Reject if an original access could observe or
    /// change the temporary, or if it might survive to the observable final memory.
    ///
    /// Initially require one subsequent store to cover the entire window. Reject unknown
    /// addresses even when the emitter labels them with a disjoint region.
    pub fn lease(&self, backing: MemLocation, active: Range<usize>) -> Result<TemporaryLease, Rejection> {
        if active.start > active.end || active.end > self.op_count {
            return Err(Rejection("invalid temporary lifetime".into()));
        }
        let word = match backing.region {
            MemRegion::Indices => self.layout.indices_word,
            MemRegion::Values => self.layout.values_word,
            _ => return Err(Rejection("temporary backing must be in indices or values".into())),
        };
        let MemOffset::Const(offset) = backing.offset else {
            return Err(Rejection("temporary backing requires a fixed offset".into()));
        };
        let width = i64::from(backing.width);
        let address = Address { word, offset };
        if width == 0 || offset < 0 || offset > self.layout.batch_size - width {
            return Err(Rejection("temporary backing exceeds the array or is empty".into()));
        }

        let start = self.layout.relative_to_indices(address).unwrap();
        let bank = start..start + width;
        if self.infer_bounds {
            if let Some(access) = self.accesses.iter().find(|a| !self.checked_footprint(a, backing, &bank)) {
                return Err(Rejection(format!(
                    "op {} ({}) address {:?}, physical {:?}, annotation {:?} lacks a proven physical footprint for the temporary lease",
                    access.index, access.opcode.as_str(), access.address_reg, access.physical, access.footprint,
                )));
            }
        }
        let first = self.accesses.partition_point(|a| a.index < active.start);
        // A mislabelled fixed access could bypass the scheduler's anti/output edges
        // into the first temporary write, even when the source-order borrow is legal.
        for access in &self.accesses[..first] {
            if let Some(a) = access.address.filter(|a| self.layout.located(*a, access.width)) {
                if a.word == word
                    && self.layout.may_overlap(Some(address), width, Some(a), access.width)
                    && access.footprint != Some(MemLocation::block(backing.region, a.offset, access.width as u32))
                {
                    return Err(Rejection(format!(
                        "op {} has an inconsistent footprint before the temporary lease",
                        access.index
                    )));
                }
            }
        }
        for access in &self.accesses[first..] {
            let overlap = if self.infer_bounds {
                let span = access.physical.as_ref().unwrap(); // checked above
                span.start < bank.end && bank.start < span.end
            } else {
                self.layout.may_overlap(Some(address), width, access.address, access.width)
            };
            if !overlap {
                continue;
            }
            if access.index >= active.end && access.writes {
                if let Some(a) = access.address {
                    if self.layout.located(a, access.width)
                        && a.word == word
                        && a.offset <= offset
                        && offset + width <= a.offset + access.width
                    {
                        return Ok(TemporaryLease { backing, overwrite_index: access.index });
                    }
                }
            }
            return Err(Rejection(format!("op {} may access the temporary before a covering overwrite", access.index)));
        }
        Err(Rejection("temporary may survive to final memory".into()))
    }
}

fn annotated_span(layout: &MemoryLayout, location: MemLocation) -> Option<Range<i64>> {
    let delta = match location.region {
        MemRegion::Tree => layout.n_nodes?.checked_neg()?,
        MemRegion::Indices | MemRegion::TreeAndIndexTail => 0,
        MemRegion::Values => layout.batch_size,
        MemRegion::InputStorage { batch_size } if i64::try_from(batch_size).ok()? == layout.batch_size => 0,
        _ => return None,
    };
    let (first, last) = match location.offset {
        MemOffset::Const(offset) => (offset, offset),
        MemOffset::Range { lo, hi } if lo < hi => (lo, hi - 1),
        _ => return None, // The hull of a pair does not prove coverage of its holes.
    };
    if location.width == 0 {
        return None;
    }
    Some(first.checked_add(delta)?..last.checked_add(delta)?.checked_add(i64::from(location.width))?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::ProblemSpec;
    use crate::kernel_builder::transform::tests::raw_program;
    use crate::types::{Engine, Operand, SsaOp, VReg};

    fn fixture() -> (ProblemSpec, SsaProgram) {
        let spec = ProblemSpec {
            rounds: 2,
            batch_size: 16,
            // The lease tests exercise restoration in both output arrays.
            values_only: false,
            ..Default::default()
        };
        let program = raw_program(&spec);
        (spec, program)
    }

    fn last_store(program: &SsaProgram, region: MemRegion) -> usize {
        program.ops.iter().rposition(|op| op.writes_memory() && op.mem_loc.unwrap().region == region).unwrap()
    }

    #[test]
    fn bounded_bank_refuses_a_pause_or_possible_arithmetic_trap() {
        for opcode in [Opcode::Pause, Opcode::Div, Opcode::Mod, Opcode::Cdiv] {
            let (spec, mut program) = fixture();
            let id = program.ops.len();
            let operation = if opcode == Opcode::Pause {
                SsaOp::new(id, Engine::Flow, opcode, None, Vec::new())
            } else {
                let zero = Operand::VReg(program.zero_vreg.unwrap());
                SsaOp::new(id, Engine::Alu, opcode, Some(VReg::scalar(program.vreg_count)), vec![zero.clone(), zero])
            };
            program.ops.insert(last_store(&program, MemRegion::Values), operation);
            let error = TemporaryMemory::analyze_bounded(&program, spec.n_nodes, spec.batch_size).err().unwrap();
            assert!(error.0.contains("may stop before a temporary restore"), "{}", error.0);
        }
    }

    #[test]
    fn cross_array_tail_blocks_its_real_index_overlap() {
        let layout = MemoryLayout::problem_with_tree(31, 16);
        let index = VReg::scalar(2);
        let values = VReg::scalar(4);
        let tail = VReg::scalar(5);
        let payload = VReg::vector(6);
        let index_bank = MemLocation::block(MemRegion::Indices, 0, VLEN as u32);
        let values_bank = MemLocation::block(MemRegion::Values, 0, VLEN as u32);
        let constant = |id, reg, value| {
            let mut op = SsaOp::new(id, Engine::Load, Opcode::Const, Some(reg), vec![Operand::Imm(value)]);
            op.produces_constant = Some(value);
            op
        };
        let pointer =
            |id, reg, header| SsaOp::new(id, Engine::Load, Opcode::Load, Some(reg), vec![Operand::VReg(header)]);
        let covering = |id, reg, footprint| {
            let mut op =
                SsaOp::new(id, Engine::Store, Opcode::Vstore, None, vec![Operand::VReg(reg), Operand::VReg(payload)]);
            op.mem_loc = Some(footprint);
            op
        };
        let mut read = SsaOp::new(5, Engine::Load, Opcode::Vload, Some(payload), vec![Operand::VReg(tail)]);
        read.mem_loc = Some(MemLocation::block(MemRegion::TreeAndIndexTail, -7, VLEN as u32));
        let index_header = VReg::scalar(1);
        let values_header = VReg::scalar(3);
        let mut program = SsaProgram {
            ops: vec![
                constant(0, index_header, layout.indices_word),
                pointer(1, index, index_header),
                constant(2, values_header, layout.values_word),
                pointer(3, values, values_header),
                constant(4, tail, layout.n_nodes.unwrap()),
                read,
                covering(6, index, index_bank),
                covering(7, values, values_bank),
            ],
            vreg_def: Default::default(),
            vreg_count: 7,
            const_alternatives: Vec::new(),
            zero_vreg: None,
            vector_group_lanes: Default::default(),
        };
        let proof = TemporaryMemory::analyze_bounded(&program, 31, 16).unwrap();
        assert_eq!(proof.lease(values_bank, 5..5).unwrap().overwrite_index, 7);
        let error = proof.lease(index_bank, 5..5).unwrap_err();
        assert!(error.0.contains("before a covering overwrite"), "{}", error.0);

        // A false tree-only annotation cannot provide the required alias edge.
        program.ops[5].mem_loc = Some(MemLocation::block(MemRegion::Tree, 0, VLEN as u32));
        let proof = TemporaryMemory::analyze_bounded(&program, 31, 16).unwrap();
        let error = proof.lease(index_bank, 5..5).unwrap_err();
        assert!(error.0.contains("lacks a proven physical footprint"), "{}", error.0);
    }

    #[test]
    fn leases_output_between_last_read_and_covering_store() {
        let (spec, program) = fixture();
        let analysis = TemporaryMemory::analyze(&program, spec.n_nodes, spec.batch_size).unwrap();
        for region in [MemRegion::Indices, MemRegion::Values] {
            let store = last_store(&program, region);
            let backing = program.ops[store].mem_loc.unwrap();
            let read =
                program.ops[..store].iter().rposition(|op| op.reads_memory() && op.mem_loc == Some(backing)).unwrap();
            let lease = analysis.lease(backing, read + 1..store).unwrap();
            assert_eq!(lease, TemporaryLease { backing, overwrite_index: store });
            let MemOffset::Const(offset) = backing.offset else { unreachable!() };
            let subwindow = MemLocation::word(region, offset + 1);
            assert_eq!(analysis.lease(subwindow, store..store).unwrap().overwrite_index, store);
            assert!(analysis.lease(backing, read..store).is_err());
            assert!(analysis.lease(backing, store..store + 1).is_err());
            assert!(analysis.lease(backing, store + 1..store + 1).is_err());
        }
    }

    #[test]
    fn refuses_unlocated_read_even_with_disjoint_region_tag() {
        let (spec, mut program) = fixture();
        let store = last_store(&program, MemRegion::Values);
        let backing = program.ops[store].mem_loc.unwrap();
        let addr = program.ops[store].srcs[0].clone();
        let mut read = SsaOp::new(
            program.ops.len(),
            Engine::Load,
            Opcode::Load,
            Some(VReg::scalar(program.vreg_count)),
            vec![addr],
        );
        read.mem_loc = Some(MemLocation::word(MemRegion::Tree, 0));
        program.ops.insert(store, read);
        let overlaps = |program: &SsaProgram| {
            TemporaryMemory::analyze(program, spec.n_nodes, spec.batch_size)
                .unwrap()
                .lease(backing, store..store)
                .is_err()
        };
        assert!(overlaps(&program));
        program.ops[store].srcs[0] = Operand::Imm(17);
        assert!(overlaps(&program));

        let lane_addresses = program.ops[store + 1].srcs[1].clone();
        program.ops[store].opcode = Opcode::LoadOffset;
        program.ops[store].srcs = vec![lane_addresses, Operand::Imm(3)];
        assert!(overlaps(&program));
    }

    #[test]
    fn refuses_invalid_windows_and_partial_overwrite() {
        let (spec, mut program) = fixture();
        let store = last_store(&program, MemRegion::Indices);
        let backing = program.ops[store].mem_loc.unwrap();
        program.ops[store].opcode = Opcode::Store;
        program.ops[store].srcs[1] = program.ops[store].srcs[0].clone();
        program.ops[store].mem_loc.as_mut().unwrap().width = 1;
        let analysis = TemporaryMemory::analyze(&program, spec.n_nodes, spec.batch_size).unwrap();
        assert!(analysis.lease(backing, store..store).is_err());
        let first_word = MemLocation { width: 1, ..backing };
        assert!(analysis.lease(first_word, store..store).is_ok());
        for invalid in [
            MemLocation::block(MemRegion::Indices, i64::MAX, 8),
            MemLocation::block(MemRegion::Values, 9, 8),
            MemLocation::block(MemRegion::Indices, -1, 1),
            MemLocation::block(MemRegion::Indices, 8, 0),
            MemLocation::word_in(MemRegion::Indices, 0, 1),
            MemLocation::word(MemRegion::ExtraRoom, 0),
        ] {
            assert!(analysis.lease(invalid, store..store).is_err());
        }
        assert!(analysis.lease(backing, store..program.ops.len() + 1).is_err());
        assert!(TemporaryMemory::analyze(&program, spec.n_nodes, usize::MAX).is_err());
    }
}
