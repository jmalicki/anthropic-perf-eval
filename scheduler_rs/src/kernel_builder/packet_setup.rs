//! Materialize subtree records in consumed index memory.

use crate::types::{MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::memory_deps::region_contains_access;
use super::packet_select::PacketSelect;
use super::tick_tock_ssa::SsaTickTockKernelBuilder;
use super::transform::graph::op_reads;
use super::SsaProgram;

#[derive(Clone, Copy)]
pub(super) struct PacketTable {
    pub depth: usize,
    pub levels: usize,
    pub offset: usize,
    pub aligned: bool,
    pub reverse_rows: bool,
    pub unit_carry: bool,
    /// Explicit physical slots for the parent, left child and right child.
    pub fields: [usize; 3],
    pub region: MemRegion,
    pub lookbehind: bool,
    pub anchor: Option<PacketAnchor>,
    pub shared: Option<SharedRecord>,
    pub tree_lease: Option<TreePacketLease>,
    pub tree_resident_restore: bool,
    /// Pad each record to this many words (`PacketRecord::stride`); `None` = natural width.
    pub pad_stride: Option<usize>,
    /// Physical distance between sparse rows. `stride()` remains the stored
    /// row width, including explicitly padded fields.
    pub sparse_pitch: Option<usize>,
    /// Records placed relative to their grandparent's record (`PacketRecord::bilinear`).
    pub bilinear: Option<BilinearPlacement>,
    /// Parent-local signed-digit placement.
    pub signed_product: Option<SignedProductParent>,
    pub terminal_two_hop: bool,
    pub two_hop_stored_prefix: bool,
}

/// Four parent rows per prefix, addressed by a selected signed step and low digit.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SignedProductParent {
    pub pitch: usize,
    pub strides: [i64; 2],
    /// Stage the first prefix tile in disposable Tree instead of Indices.
    #[serde(default)]
    pub tree_offset: Option<usize>,
}

impl SignedProductParent {
    fn start(self, origin: usize, ordinal: usize) -> i64 {
        let digit = 3 - (ordinal & 3);
        let base = origin as i128 + self.pitch as i128 * (ordinal >> 2) as i128;
        let offset = self.strides[digit >> 1] as i128 * ((digit & 1) as i128 - 2);
        (base + offset).clamp(i64::MIN as i128, i64::MAX as i128) as i64
    }
}

/// Chain part C (docs/research/chain-layout-plan.md): the record of the level-d node below the
/// level-(d-2) record at p, reached by branch bits b (at d-2) and b' (at d-1,
/// 1 on the left), starts at `p + strides[b] * (b' - 2)`. The source layout
/// computes p from its physical linear row or its validated signed-product placement.
/// The emitted address is
/// `FMA(select(b, strides[1], strides[0]), lazy | !1, p)` from the grandparent's address p
/// (R31: `lazy | !1 = b' - 2`; R38: the address equals the placement).
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BilinearPlacement {
    pub strides: [i64; 2],
    pub source_offset: usize,
    pub source_stride: usize,
    pub source_signed_product: Option<SignedProductParent>,
    /// Derived internally from the source packet descriptor.
    #[serde(skip)]
    pub(super) source_reverse_rows: bool,
}

impl BilinearPlacement {
    /// Start (region offset) of the record of level-order node `parent` at `depth`.
    pub(super) fn start(self, depth: usize, parent: usize) -> i64 {
        let node = (1usize << depth) - 1 + parent;
        let child = (node - 1) / 2;
        let grand = (child - 1) / 2;
        let left = |n: usize| i64::from(n % 2 == 1);
        let source_rows = 1usize << (depth - 2);
        let source = grand - (source_rows - 1);
        let physical_source = if self.source_reverse_rows { source_rows - 1 - source } else { source };
        let base = self.source_signed_product.map_or_else(
            || self.source_offset as i128 + self.source_stride as i128 * physical_source as i128,
            |placement| placement.start(self.source_offset, source) as i128,
        );
        let offset = self.strides[left(child) as usize] as i128 * (left(node) - 2) as i128;
        (base + offset).clamp(i64::MIN as i128, i64::MAX as i128) as i64
    }
}

/// Eight packed tiles with D3, D5 and D7 records at fixed root/child ports.
/// The ordinary node ordinal selects the tile; its complemented path bits
/// select the offsets inside the tile.
pub(super) struct TerminalTwoHop;

impl TerminalTwoHop {
    pub const PITCH: usize = 63;
    pub const CENTER: usize = 30;
    pub const CELLS: usize = 8 * Self::PITCH;
    pub const FIELDS: [usize; 3] = [2, 0, 1];
    pub const PREFIX_PITCH: usize = 84;
    pub const PREFIX_CENTER: usize = 36;
    pub const PREFIX_FIELDS: [usize; 3] = [4, 6, 7];
    pub const PREFIX_PORT: usize = 5;
    pub const PREFIX_TREE_START: usize = 7;
    pub const PREFIX_TREE_NODES: usize = (1 << 11) - 1;
    pub const PREFIX_TREE_TILES: usize = 2;
    pub const PREFIX_TREE_WORDS: usize = Self::PREFIX_TREE_TILES * Self::PREFIX_PITCH;
    pub const PREFIX_INPUT_WORDS: usize = (8 - Self::PREFIX_TREE_TILES) * Self::PREFIX_PITCH;
    pub const PREFIX_CELLS: usize = 8 * Self::PREFIX_PITCH;

    pub fn steps(depth: usize) -> [i64; 2] {
        match depth {
            5 => [9, 24],
            7 => [-3, 3],
            _ => unreachable!("validated terminal packet hop"),
        }
    }

    pub fn prefix_steps(depth: usize) -> [i64; 2] {
        match depth {
            5 => [12, 32],
            7 => [-4, 4],
            _ => unreachable!("validated prefix packet hop"),
        }
    }

    fn prefix_start(depth: usize, ordinal: usize) -> i64 {
        if depth == 3 {
            return (ordinal * Self::PREFIX_PITCH + Self::PREFIX_CENTER) as i64;
        }
        let digit = 3 - (ordinal & 3);
        let low = (digit & 1) as i64;
        let factor = if depth == 5 { 2 * low - 1 } else { low - 2 };
        Self::prefix_start(depth - 2, ordinal >> 2) + Self::prefix_steps(depth)[digit >> 1] * factor
    }

    fn start(depth: usize, ordinal: usize) -> i64 {
        if depth == 3 {
            return (ordinal * Self::PITCH + Self::CENTER) as i64;
        }
        // Heap order is LL, LR, RL, RR. The mirrored bits are 1 on left.
        let steps = Self::steps(depth);
        let digit = 3 - (ordinal & 3);
        let low = (digit & 1) as i64;
        let factor = if depth == 5 { 2 * low - 1 } else { low - 2 };
        Self::start(depth - 2, ordinal >> 2) + steps[digit >> 1] * factor
    }
}

#[derive(Clone, Copy, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TreePacketLease {
    /// First heap offset overwritten in the borrowed tree band.
    pub offset: usize,
    /// Parent at the boundary between the banks.
    pub first_parent: usize,
    /// Place the first rows at the tree tail and the remaining rows at the
    /// start of the contiguous input bank, preserving a single affine address.
    #[serde(default)]
    pub tree_first: bool,
}

#[derive(Clone, Copy, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PacketAnchor {
    /// Build later rows from earlier pointers so power-of-two setup increments can be shared.
    #[serde(default)]
    pub chain_setup_offsets: bool,
    /// Let an anchor field also address the target block's setup store when identical.
    #[serde(default)]
    pub share_staging_address: bool,
    /// Store addresses into the original heap rather than a descendant packet table.
    #[serde(default)]
    pub raw_tree: bool,
    /// Consume loaded scalar words in the numeric address readout. For a record target the
    /// stored word denotes one row past the rightmost sibling, never an actual memory read.
    #[serde(default)]
    pub direct_words: bool,
    pub field: usize,
    pub target_depth: usize,
    /// Store all four target addresses in ordinary child order.
    #[serde(default)]
    pub per_descendant: bool,
    /// Leading child pair followed by anchors ordered with the earlier bit
    /// varying first. The child and continuation can then share a bank route.
    #[serde(default)]
    pub coupled_child: bool,
    /// Keep the four scalar fields in each loaded record for a late two-bit select.
    #[serde(default)]
    pub scalar_descendant_select: bool,
    /// Store the right child's address for each of the two first-bit arms.
    #[serde(default)]
    pub half_anchors: bool,
}

impl PacketAnchor {
    pub(super) fn width(self) -> usize {
        if self.per_descendant { 4 } else if self.half_anchors { 2 } else { 1 }
    }

    fn target_child(self, field: usize) -> Option<usize> {
        let slot = field.checked_sub(self.field)?;
        (slot < self.width()).then(|| {
            if self.coupled_child { (slot >> 1) | ((slot & 1) << 1) }
            else if self.per_descendant { slot } else if self.half_anchors { 2 * slot + 1 } else { 3 }
        })
    }
}

#[derive(Clone, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AnchorBank {
    /// Start of three aligned output-value blocks. Their final stores restore the frame.
    pub offset: usize,
    /// A separate restored bank for the coupled child, if it cannot share the
    /// continuation's backing. The alignment is translated by the offset difference.
    pub child_offset: Option<usize>,
    /// Read the adjacent continuation pair from the original packet in scratch.
    #[serde(default)]
    pub demanded_views: bool,
    pub users: Vec<usize>,
}

/// A four-level payload with a common parent window and an affine
/// second lookup. Descendants are in ordinary left-to-right tree order.
#[derive(Clone, Copy, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SharedRecord {
    pub row_words: usize,
    pub legacy_start: usize,
    pub starts: [usize; 4],
    #[serde(default)]
    pub digit_stride: [usize; 2],
    /// Indexed by the complemented first bit (0 = right, 1 = left).
    pub signed_steps: Option<[i64; 2]>,
    /// Affine displacement per mirrored two-bit digit, shared with the next pointer.
    pub joint_digit_stride: Option<i64>,
    /// Fold the joint displacement into one signed Boolean before widening the digit.
    #[serde(default)]
    pub signed_digit_bias: bool,
    pub parent_fields: [usize; 3],
    pub descendant_fields: [[usize; 3]; 4],
}

impl SharedRecord {
    /// The contribution -4 can be folded into the high bit and -2 into the low bit.
    pub(super) fn signed_digit_offset(self) -> Option<i64> {
        if !self.signed_digit_bias {
            return None;
        }
        let step = self.joint_digit_stride?;
        let last = i64::try_from(self.starts[3]).ok()?;
        let parent = i64::try_from(self.legacy_start).ok()?;
        let displacement = last.checked_sub(parent)?;
        [-4, -2].into_iter().find(|&offset| step.checked_mul(offset) == Some(displacement))
    }

    pub(super) fn lanes(self, role: usize) -> [usize; 4] {
        std::array::from_fn(|case| self.descendant_fields[case][role] - self.starts[case])
    }

    pub(super) fn field_map(self) -> [usize; 15] {
        std::array::from_fn(|role| match role {
            0..=2 => self.parent_fields[role],
            3..=6 => self.descendant_fields[role - 3][0],
            _ => self.descendant_fields[(role - 7) / 2][1 + (role - 7) % 2],
        })
    }

    pub(super) fn uses_signed_lookup(self) -> bool {
        self.signed_steps.is_some() || self.joint_digit_stride.is_some()
    }

    pub(super) fn child_fields(self, descendant: bool) -> [usize; 3] {
        if descendant {
            self.descendant_fields[0].map(|field| field - self.starts[0])
        } else {
            self.parent_fields.map(|field| field - self.legacy_start)
        }
    }

    fn valid_windows(self) -> bool {
        let in_window = |start, fields: [usize; 3]| {
            start < self.row_words && fields.iter().all(|field| (start..start + VLEN).contains(field))
        };
        if (self.signed_digit_bias && self.signed_digit_offset().is_none())
            || !(15..=32).contains(&self.row_words)
            || self.digit_stride != [0, 0]
            || !in_window(self.legacy_start, self.parent_fields)
        {
            return false;
        }
        let mut words = self.field_map();
        words.sort_unstable();
        if words[14] >= self.row_words || words.windows(2).any(|pair| pair[0] == pair[1]) {
            return false;
        }
        for (case, &start) in self.starts.iter().enumerate() {
            // Enumerate LL, LR, RL, RR. Each address is the existing parent
            // window plus the first selector's signed step times (second_left - 2).
            let expected = match (self.signed_steps, self.joint_digit_stride) {
                (Some(steps), None) => {
                    let step = steps[usize::from(case < 2)];
                    let factor = i64::from(case % 2 == 0) - 2;
                    step.checked_mul(factor).and_then(|delta| delta.checked_add(self.legacy_start as i64))
                }
                (None, Some(step)) if step % 2 != 0 && (-31..=31).contains(&step) => {
                    step.checked_mul(3 - case as i64).and_then(|delta| delta.checked_add(self.starts[3] as i64))
                }
                _ => None,
            }
                .and_then(|address| usize::try_from(address).ok());
            if expected != Some(start) || !in_window(start, self.descendant_fields[case]) {
                return false;
            }
        }
        // The same physical lanes must implement each role on every path.
        (0..3).all(|role| self.lanes(role).windows(2).all(|pair| pair[0] == pair[1]))
    }

    pub(super) fn validate(self) -> bool {
        if self.uses_signed_lookup() {
            return self.valid_windows();
        }
        if self.signed_digit_bias || !(15..=32).contains(&self.row_words)
            || self.legacy_start > self.row_words - VLEN
            || self.starts.iter().any(|&start| start > self.row_words - VLEN)
            || self.digit_stride.iter().any(|&digit| digit >= self.row_words)
        {
            return false;
        }
        for case in 0..4 {
            let expect = self.starts[0] + self.digit_stride[0] * (case / 2)
                + self.digit_stride[1] * (case % 2);
            if self.starts[case] != expect
                || self.descendant_fields[case].iter().any(|&field| {
                    !(expect..expect + VLEN).contains(&field)
                })
            {
                return false;
            }
        }
        let mut map = self.field_map();
        if map[..7].iter().any(|field| {
            !(self.legacy_start..self.legacy_start + VLEN).contains(field)
        }) {
            return false;
        }
        map.sort_unstable();
        map.windows(2).all(|pair| pair[0] != pair[1])
    }
}

#[derive(Clone, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PacketRecord {
    pub depth: usize,
    pub offset: usize,
    pub fields: [usize; 3],
    pub anchor: Option<PacketAnchor>,
    #[serde(default)]
    pub lookup: RecordLookup,
    /// Groups that read the shared record; omitted means every group.
    pub users: Option<Vec<usize>>,
    /// Restrict an anchor lookup to these users; other users use mirrored lookup.
    pub anchor_users: Option<Vec<usize>>,
    /// Permit overwriting consumed input values until their final stores.
    #[serde(default)]
    pub lease_values: bool,
    /// Place the unused vector lanes before the record rather than after it.
    #[serde(default)]
    pub lookbehind: bool,
    pub shared: Option<SharedRecord>,
    /// Groups that use the descendant window. Others retain the parent payload
    /// for depth d+2 and the ordinary native lookup for d+3.
    pub shared_users: Option<Vec<usize>>,
    /// Back the suffix of this record table with tree words until their first visit.
    pub tree_lease: Option<TreePacketLease>,
    /// Replace the final D3 lookup using a compact restored tree bank.
    pub signed_revisit_tree_offset: Option<usize>,
    #[serde(default)]
    pub anchor_banks: Vec<AnchorBank>,
    /// Record stride in words, at least the record's own width (fields + anchor); the extra
    /// words are padding. A 4-word D3 record table lets bilinear D5 placements exist
    /// (docs/research/chain-layout-plan.md, stage 1).
    pub stride: Option<usize>,
    /// Physical pitch for sparse linear rows. Setup only writes vector blocks
    /// holding one of the row's fields.
    pub pitch: Option<usize>,
    /// Place plain records in descending ordinal order within the same storage band.
    #[serde(default)]
    pub reverse_rows: bool,
    /// Use ADD or SUB for an outgoing affine carry whose multiplier is exactly +1 or -1.
    #[serde(default)]
    pub unit_carry: bool,
    /// Store the whole table in tree memory at this heap offset (`offset` must then be 0),
    /// overwriting tree words that only setup reads. Permanent placement needs a memory
    /// contract that may write the tree. Set tree_resident_restore to borrow the original
    /// record band and return its words after the final visit. A disjoint tree
    /// offset snapshots its own destination blocks and keeps the original heap
    /// loads as payload sources.
    pub tree_resident: Option<usize>,
    /// Restore the original contiguous source blocks after the final packet visit.
    #[serde(default)]
    pub tree_resident_restore: bool,
    /// Users of this table continue two levels down with a pointer computed from the record's
    /// address instead of the index: `forest_p + node` from `p - 2 b_d - b_{d+1} + K`. Needs a
    /// 4-word stride (heap-ordered records make the offset independent of the node) and a raw
    /// gather two rounds after the visit (docs/research/chain-layout-plan.md, part B).
    #[serde(default)]
    pub continue_pointer: bool,
    /// With `continue_pointer`: form the offset K - 2b - b' with three selects over constants
    /// and one add (the 864 form) rather than FMA + sub + add. Each select is a SelectChoice
    /// (flow VSELECT or one multiply_add), so the scheduler places it.
    #[serde(default)]
    pub continue_pointer_flow: bool,
    /// Place records relative to the grandparent record table instead of by stride (part C).
    pub bilinear: Option<BilinearPlacement>,
    /// Parent-local signed-digit placement.
    pub signed_product: Option<SignedProductParent>,
    /// Move a single anchor into a vector through one of this many 8-word banks (the
    /// first value blocks; group g uses bank g mod count): eight scalar stores right after the
    /// record loads, then one vload, instead of an 8-lane ALU transpose (the 864 form). The
    /// output stores rewrite the value blocks afterwards.
    pub anchor_bank_count: Option<usize>,
    /// Use SelectChoices for digit production. A single-anchor lookup forms 2b + b' as
    /// `select(b, select(b', 3, 2), b')`. A bilinear lookup forms b' - 2 from its Boolean
    /// path bit with `select(b', -1, -2)`. The scheduler can use FLOW or VALU.
    #[serde(default)]
    pub digit_flow: bool,
    /// Pack D3, D5 and D7 together, using their two FMA address hops.
    #[serde(default)]
    pub terminal_two_hop: bool,
    /// Store the next raw rank in each D7 packet, with two restored shallow tiles.
    #[serde(default)]
    pub two_hop_stored_prefix: bool,
    /// Use direct copies instead of the early bank for these D7 groups.
    #[serde(default)]
    pub two_hop_prefix_copy_groups: Vec<usize>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, serde::Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum RecordLookup {
    #[default]
    Mirrored,
    Anchor,
}

impl PacketRecord {
    pub(super) fn unlinked_table(&self, batch_size: usize) -> PacketTable {
        PacketTable {
            depth: self.depth, levels: if self.shared.is_some() { 3 } else { 2 },
            offset: self.tree_resident.unwrap_or(self.offset), aligned: false, reverse_rows: self.reverse_rows, unit_carry: self.unit_carry,
            fields: self.fields, anchor: self.anchor, shared: self.shared, lookbehind: self.lookbehind,
            region: match (self.tree_resident, self.lease_values) {
                (Some(_), _) => MemRegion::Tree,
                (None, true) => MemRegion::InputStorage { batch_size },
                (None, false) => MemRegion::Indices,
            },
            tree_lease: self.tree_lease,
            tree_resident_restore: self.tree_resident_restore,
            pad_stride: self.stride,
            sparse_pitch: self.pitch,
            bilinear: self.bilinear,
            signed_product: self.signed_product,
            terminal_two_hop: self.terminal_two_hop,
            two_hop_stored_prefix: self.two_hop_stored_prefix,
        }
    }

    pub(super) fn signed_revisit_table(&self, batch_size: usize) -> Option<PacketTable> {
        let start = self.signed_revisit_tree_offset?;
        Some(PacketTable {
            region: MemRegion::Tree,
            bilinear: Some(BilinearPlacement {
                // The two D1 prefixes differ by fifteen words. The two D2
                // halves move by six or nine words per signed low digit.
                source_offset: start.checked_sub(6)?,
                source_stride: 15,
                source_signed_product: None,
                strides: [-9, -6],
                source_reverse_rows: false,
            }),
            ..self.unlinked_table(batch_size)
        })
    }

    pub(super) fn uses_group(&self, group: usize) -> bool {
        self.users.as_ref().is_none_or(|users| users.contains(&group))
    }

    pub(super) fn uses_anchor(&self, group: usize) -> bool {
        self.lookup == RecordLookup::Anchor && self.uses_group(group)
            && self.anchor_users.as_ref().is_none_or(|users| users.contains(&group))
    }
}

impl PacketTable {
    pub(super) fn heap_source_offset(self) -> usize {
        self.parents() - 1
    }

    pub(super) fn relocated_restore(self) -> bool {
        self.tree_resident_restore && self.offset != self.heap_source_offset()
    }

    fn parents(self) -> usize {
        1 << self.depth
    }

    pub(super) fn record_words(self) -> usize {
        if self.shared.is_some() { 15 } else { (1 << self.levels) - 1 }
    }

    /// Heap words from this one on belong to levels the table does not hold.
    pub(super) fn level_limit(self) -> usize {
        (1 << (self.depth + self.levels)) - 1
    }

    /// A padding word of a tree-resident table that lies on a level the table does not hold
    /// (a deeper node another round still reads): setup writes the tree's own word back.
    pub(super) fn writes_through(self, word: usize) -> bool {
        let natural = self.record_words() + self.anchor.map_or(0, PacketAnchor::width);
        self.region == MemRegion::Tree && self.tree_lease.is_none() && self.shared.is_none()
            && word % self.stride() >= natural && self.offset + word >= self.level_limit()
    }

    pub fn stride(self) -> usize {
        if let Some(layout) = self.shared {
            layout.row_words
        } else if self.aligned {
            VLEN
        } else if let Some(stride) = self.pad_stride {
            stride
        } else {
            self.record_words() + self.anchor.map_or(0, PacketAnchor::width)
        }
    }

    pub(super) fn pitch(self) -> usize {
        self.sparse_pitch.unwrap_or_else(|| self.stride())
    }

    pub(super) fn signed_stride(self) -> i64 {
        let width = self.pitch() as i64;
        if self.reverse_rows { -width } else { width }
    }

    /// The address of ordinal zero relative to the table's runtime storage base.
    pub(super) fn carry_origin(self) -> i64 {
        self.start_offset() + (self.row_position(0) * self.pitch()) as i64
    }

    /// Reversal is its own inverse, so physical and logical row ordinals use the same map.
    pub(super) fn row_position(self, ordinal: usize) -> usize {
        if self.reverse_rows { self.parents() - 1 - ordinal } else { ordinal }
    }

    /// Cancel the even part of the signed source stride before modular division.
    pub(super) fn carry_scale_terms(self, target_stride: i64, levels: usize) -> Option<(u32, u32)> {
        let old_stride = self.signed_stride();
        if old_stride == 0 {
            return None;
        }
        let even = old_stride.unsigned_abs().trailing_zeros();
        let span = 1i64.checked_shl(levels.try_into().ok()?)?;
        let numerator = target_stride.checked_mul(span)?;
        (numerator.unsigned_abs().trailing_zeros() >= even)
            .then(|| ((numerator >> even) as u32, (old_stride >> even) as u32))
    }

    pub fn stored_words(self) -> usize {
        self.parents() * self.stride()
    }

    pub fn tree_end(self) -> usize {
        self.parents() * (1 << self.levels) - 1
    }

    pub fn read_prefix(self) -> usize {
        if self.lookbehind { VLEN - self.stride() } else { 0 }
    }

    pub(super) fn is_scattered(self) -> bool {
        self.signed_product.is_some() || self.bilinear.is_some()
    }

    /// Region offsets of every record start of a signed-product or bilinear table.
    pub(super) fn scattered_starts(self) -> Option<Vec<i64>> {
        if let Some(placement) = self.signed_product {
            return Some((0..self.parents()).map(|parent| placement.start(self.offset, parent)).collect());
        }
        let placement = self.bilinear?;
        Some((0..self.parents()).map(|parent| placement.start(self.depth, parent)).collect())
    }

    pub(super) fn signed_split(self) -> Option<(usize, usize)> {
        let signed = self.signed_product.or_else(|| self.bilinear?.source_signed_product)?;
        Some((signed.pitch, signed.tree_offset?))
    }

    /// Map an aligned block in the logical two-tile layout to its real storage.
    fn scattered_storage(self, offset: usize) -> (MemRegion, usize) {
        match self.signed_split() {
            Some((pitch, tree_offset)) if offset < pitch => (MemRegion::Tree, tree_offset + offset),
            Some((pitch, _)) => (MemRegion::Indices, offset - pitch),
            None => (self.region, offset),
        }
    }

    pub(super) fn terminal_starts(self) -> impl Iterator<Item = i64> {
        (0..self.parents()).map(move |ordinal| {
            if self.two_hop_stored_prefix {
                TerminalTwoHop::prefix_start(self.depth, ordinal)
            } else {
                TerminalTwoHop::start(self.depth, ordinal)
            }
        })
    }

    pub fn read_end(self) -> usize {
        if self.sparse_pitch.is_some() {
            return self.offset + (self.parents() - 1) * self.pitch() + VLEN;
        }
        if self.terminal_two_hop {
            let end = self.terminal_starts().max().unwrap() + VLEN as i64;
            return end as usize - if self.two_hop_stored_prefix { TerminalTwoHop::PREFIX_TREE_WORDS } else { 0 };
        }
        if let Some(starts) = self.scattered_starts() {
            return usize::try_from(starts.iter().max().unwrap().saturating_add(VLEN as i64)).unwrap_or(usize::MAX);
        }
        if let Some(layout) = self.shared.filter(|layout| layout.uses_signed_lookup()) {
            let last_window = layout.legacy_start.max(*layout.starts.iter().max().unwrap());
            let read_end = self.offset + (self.parents() - 1) * self.stride() + last_window + VLEN;
            read_end.max(self.offset + self.stored_words())
        } else if self.shared.is_some() {
            self.offset + self.stored_words()
        } else {
            self.offset + self.input_words() - self.stride() + VLEN - self.read_prefix()
        }
    }

    pub(super) fn input_words(self) -> usize {
        self.tree_lease.map_or(self.stored_words(), |lease| {
            let parents = if lease.tree_first { self.parents() - lease.first_parent } else { lease.first_parent };
            parents * self.stride()
        })
    }

    pub(super) fn tree_words(self) -> usize {
        self.stored_words() - self.input_words()
    }

    /// Whether the primary storage pointers coincide. A split lease keeps its secondary
    /// tree band separate; callers check the bands with `tree_word_span`.
    pub(super) fn shares_storage_with(self, other: Self) -> bool {
        (self.region == MemRegion::Tree) == (other.region == MemRegion::Tree)
    }

    /// Wholly in tree memory, no lease (`PacketRecord::tree_resident`).
    pub(super) fn is_tree_resident(self) -> bool {
        self.region == MemRegion::Tree && self.tree_lease.is_none()
    }

    /// A tree-resident table whose visits use a single affine base and row stride.
    pub(super) fn is_linear_tree_carry(self) -> bool {
        self.is_tree_resident()
            && self.levels == 2
            && self.anchor.is_none()
            && self.shared.is_none()
            && self.bilinear.is_none()
            && !self.lookbehind
            && !self.terminal_two_hop
            && !self.two_hop_stored_prefix
    }

    /// Heap words (half-open) this table holds in tree memory: a tree lease's band, or every
    /// word a tree-resident table stores or reads. `None` for a table wholly on the index side.
    /// Two tables whose spans meet overlap, whatever kind each is (`check_packet_records`).
    pub(super) fn tree_word_span(self) -> Option<(usize, usize)> {
        if let Some(lease) = self.tree_lease {
            return Some((lease.offset, lease.offset + self.tree_words()));
        }
        (self.region == MemRegion::Tree)
            .then(|| (self.offset, (self.offset + self.stored_words()).max(self.read_end())))
    }

    pub(super) fn storage_at(self, word: usize) -> (MemRegion, usize) {
        if let Some(placement) = self.bilinear {
            let start = placement.start(self.depth, word / self.stride());
            return (self.region, (start + (word % self.stride()) as i64) as usize);
        }
        if let Some(lease) = self.tree_lease {
            let boundary = lease.first_parent * self.stride();
            match (lease.tree_first, word < boundary) {
                (true, true) => return (MemRegion::Tree, lease.offset + word),
                (true, false) => return (self.region, self.offset + word - boundary),
                (false, false) => return (MemRegion::Tree, lease.offset + word - boundary),
                (false, true) => {}
            }
        }
        if self.sparse_pitch.is_some() {
            let (parent, lane) = (word / self.stride(), word % self.stride());
            return (self.region, self.offset + parent * self.pitch() + lane);
        }
        (self.region, self.offset + word)
    }

    /// Actual vector writes and their field owners. A sparse or bilinear table
    /// has physical block offsets. Dense offsets are logical and may cross a
    /// storage boundary through `storage_at`.
    pub(super) fn setup_blocks(self) -> Vec<(usize, [Option<usize>; VLEN])> {
        let starts = self.scattered_starts().or_else(|| {
            self.sparse_pitch.map(|pitch| (0..self.parents()).map(|row| (self.offset + row * pitch) as i64).collect())
        });
        if let Some(starts) = starts {
            let mut blocks = std::collections::BTreeMap::<usize, [Option<usize>; VLEN]>::new();
            for (parent, &start) in starts.iter().enumerate() {
                for field in 0..self.stride() {
                    let position = start as usize + field;
                    blocks.entry(position / VLEN * VLEN).or_insert([None; VLEN])[position % VLEN] =
                        Some(parent * self.stride() + field);
                }
            }
            blocks.into_iter().collect()
        } else {
            (0..self.stored_words()).step_by(VLEN)
                .map(|offset| (offset, std::array::from_fn(|i| Some(offset + i)))).collect()
        }
    }

    pub(super) fn setup_block_location(self, offset: usize) -> (MemRegion, usize) {
        if self.is_scattered() {
            self.scattered_storage(offset)
        } else if self.sparse_pitch.is_some() {
            (self.region, offset)
        } else {
            self.storage_at(offset)
        }
    }

    /// The setup iterator is in physical order for each of these single-base
    /// tables. Compare full writes, including padding outside the logical rows.
    pub(super) fn setup_overlaps(self, other: Self) -> bool {
        let starts = |table: Self| table.setup_blocks().into_iter()
            .map(move |(offset, _)| table.setup_block_location(offset).1);
        let mut other_starts = starts(other).peekable();
        for start in starts(self) {
            while other_starts.peek().is_some_and(|&right| right + VLEN <= start) {
                other_starts.next();
            }
            if other_starts.peek().is_some_and(|&right| right < start + VLEN) {
                return true;
            }
        }
        false
    }

    pub(super) fn restore_round(self) -> Option<usize> {
        self.tree_lease.map(|lease| (lease.offset + 1).ilog2() as usize)
    }

    pub fn read_location(self) -> MemLocation {
        let width = VLEN as u32;
        if let Some(pitch) = self.sparse_pitch {
            return MemLocation {
                region: self.region,
                offset: MemOffset::Strided { first: self.offset as i64, pitch: pitch as u32, count: self.parents() as u32 },
                width,
            };
        }
        if let Some(lease) = self.tree_lease {
            let MemRegion::InputStorage { batch_size } = self.region else { unreachable!() };
            let tree_start = (lease.offset - self.read_prefix()) as i64;
            let tree_end = if lease.tree_first {
                // A vector at the boundary can span both banks. Describe all
                // its words in each region, including unused payload lanes.
                (lease.offset + self.tree_words() - VLEN + 1) as i64
            } else {
                tree_start + (self.tree_words() - self.stride()) as i64 + 1
            };
            let (lo, hi) = if lease.tree_first {
                // A forward read can touch up to five words beyond the
                // final three-word row. Include them in the input alias range.
                (0, (self.input_words() - self.stride() - self.read_prefix() + 1) as i64)
            } else {
                let lo = self.start_offset();
                (lo, lo + (self.input_words() - self.stride()) as i64 + 1)
            };
            return MemLocation {
                region: MemRegion::SplitPacket { batch_size, tree_start, tree_end },
                offset: MemOffset::Range { lo, hi }, width,
            };
        }
        if self.two_hop_stored_prefix {
            let boundary = TerminalTwoHop::PREFIX_TREE_WORDS as i64;
            let tree_start = TerminalTwoHop::PREFIX_TREE_START as i64 + self.terminal_starts().min().unwrap();
            let first_input = self.terminal_starts().filter(|&start| start >= boundary - 4).min().unwrap() - boundary;
            // The first input-backed D7 packet starts four words before Indices.
            // Its unused leading lanes are still physical reads of the tree tail.
            // SplitPacket has one tree range, so include both tree spans conservatively.
            let tree_end = if first_input < 0 {
                (TerminalTwoHop::PREFIX_TREE_NODES + 1 - VLEN) as i64
            } else {
                self.terminal_starts().filter(|&start| start < boundary - 4).max().unwrap()
                    + TerminalTwoHop::PREFIX_TREE_START as i64 + 1
            };
            let lo = first_input.max(0);
            let hi = self.read_end() as i64 - VLEN as i64 + 1;
            let MemRegion::InputStorage { batch_size } = self.region else { unreachable!() };
            return MemLocation {
                region: MemRegion::SplitPacket { batch_size, tree_start, tree_end },
                offset: MemOffset::Range { lo, hi }, width,
            };
        }
        if self.terminal_two_hop {
            let lo = self.terminal_starts().min().unwrap();
            let hi = self.read_end() as i64 - VLEN as i64 + 1;
            return MemLocation { region: self.region, offset: MemOffset::Range { lo, hi }, width };
        }
        if let Some((pitch, tree_offset)) = self.signed_split() {
            let starts = self.scattered_starts().expect("split signed tables have scattered starts");
            let to_range = |second: bool| {
                let selected = starts.iter().filter(|&&start| (start >= pitch as i64) == second);
                let shift = if second { -(pitch as i64) } else { tree_offset as i64 };
                let lo = selected.clone().min().expect("validated prefix tile") + shift;
                let hi = selected.max().expect("validated prefix tile") + shift + 1;
                (lo, hi)
            };
            let (tree_start, tree_end) = to_range(false);
            let (lo, hi) = to_range(true);
            // The input range is wholly in Indices. The first tile's separate Tree
            // range lets ordering retain each original reader before its block write.
            let MemRegion::InputStorage { batch_size } = self.region else { unreachable!() };
            return MemLocation {
                region: MemRegion::SplitPacket { batch_size, tree_start, tree_end },
                offset: MemOffset::Range { lo, hi },
                width,
            };
        }
        if let Some(starts) = self.scattered_starts() {
            return MemLocation {
                region: self.region,
                offset: MemOffset::Range { lo: *starts.iter().min().unwrap(), hi: starts.iter().max().unwrap() + 1 },
                width,
            };
        }
        let lo = self.start_offset();
        MemLocation {
            region: self.region,
            offset: MemOffset::Range {
                lo,
                hi: lo + ((self.parents() - 1) * self.pitch()) as i64 + 1,
            },
            width,
        }
    }

    pub(super) fn start_offset(self) -> i64 {
        let tree_prefix = if self.tree_lease.is_some_and(|lease| lease.tree_first) {
            self.tree_words()
        } else {
            0
        };
        (self.offset + self.shared.map_or(0, |layout| layout.legacy_start)) as i64
            - (self.read_prefix() + tree_prefix) as i64
    }

    pub(super) fn shared_read_location(self, layout: SharedRecord) -> MemLocation {
        let lo = self.offset + *layout.starts.iter().min().unwrap();
        let hi = self.offset + (self.parents() - 1) * self.stride() + *layout.starts.iter().max().unwrap() + 1;
        MemLocation {
            region: self.region,
            offset: MemOffset::Range { lo: lo as i64, hi: hi as i64 },
            width: VLEN as u32,
        }
    }

    /// Translate a breadth-first record position into its offset in the source band.
    /// At descendant level k, the band has (2^k - 1) nodes on earlier levels per parent.
    fn heap_offset(self, parent: usize, word: usize) -> usize {
        let level_width = 1 << (word + 1).ilog2();
        (self.parents() - 1) * (level_width - 1) + level_width * parent + word
    }

    pub fn field(self, role: usize) -> usize {
        if let Some(layout) = self.shared {
            layout.field_map()[role] - layout.legacy_start
        } else {
            self.fields.get(role).copied().unwrap_or(role)
        }
    }
}

/// An absolute Header access has a different Tree-relative range on each supported ABI.
fn header_tree_ranges(loc: MemLocation) -> [(i64, i64); 2] {
    let (lo, hi) = loc.word_range();
    [7, 8].map(|base| (lo.saturating_sub(base), hi.saturating_sub(base)))
}

/// Rows retain their three live fields under a uniform displacement. A full
/// VLOAD at the last row can see five different words beyond the staged bank.
/// Verify that none of those words can escape through a scalar or whole-vector
/// reader in the actual emitted program, including the packet scratch readout.
fn check_relocated_packet_readers(program: &SsaProgram, table: PacketTable) -> Result<(), String> {
    use std::collections::HashSet;

    // Header addresses are absolute on both ABIs. Its first VLOAD may
    // straddle Tree+0; the general region classifier only bounds Header
    // against the input slabs, so check the leased Tree interval explicitly.
    for loc in program.ops.iter().filter_map(|op| op.mem_loc).filter(|loc| loc.region == MemRegion::Header) {
        if header_tree_ranges(loc).into_iter().any(|(lo, hi)| {
            lo < (table.offset + table.stored_words()) as i64 && (table.offset as i64) < hi
        }) {
            return Err("an absolute header access overlaps the relocated tree packet".into());
        }
    }
    let mut packets = HashSet::new();
    let mut unused = HashSet::<VReg>::new();
    let read_location = table.read_location();
    for op in program.ops.iter().filter(|op| op.mem_loc == Some(read_location)) {
        let Some(dest) = op.dest.filter(|dest| dest.is_vector()) else {
            return Err("relocated packet read needs a vector result".into());
        };
        let Some(lanes) = program.vector_group_lanes.get(&dest).filter(|lanes| lanes.len() == VLEN) else {
            return Err("relocated packet read needs explicit word aliases".into());
        };
        if op.opcode != Opcode::Vload || op.live_out || op.trace_id.is_some() || !packets.insert(dest) {
            return Err("relocated packet footprint needs private full-vector loads".into());
        }
        unused.extend(&lanes[table.stride()..]);
    }
    if packets.is_empty() {
        return Err("relocated packet has no emitted reads".into());
    }
    if program.vector_group_lanes.iter().any(|(dest, lanes)| {
        !packets.contains(dest) && lanes.iter().any(|lane| unused.contains(lane))
    }) {
        return Err("a relocated packet's trailing words escape through another vector alias".into());
    }
    for op in &program.ops {
        if op_reads(op).any(|reg| unused.contains(&reg)) {
            return Err(format!("op {} reads an unstaged trailing packet word", op.id));
        }
        if op_reads(op).any(|reg| packets.contains(&reg)) {
            if op.opcode != Opcode::DemandedPacketSelect {
                return Err(format!("op {} reads a whole relocated packet outside a demanded packet select", op.id));
            }
            let select = PacketSelect::parse(op)?;
            if select.tail || packets.contains(&select.predicate)
                || op.delta_vreg.is_some_and(|reg| packets.contains(&reg))
            {
                return Err(format!("op {} reads unstaged words from a relocated packet vector", op.id));
            }
        }
    }
    Ok(())
}

#[derive(serde::Serialize)]
pub(crate) struct RestoredPlacementWindows {
    depth: usize,
    source: usize,
    staged_words: usize,
    read_words: usize,
    first_stage_id: usize,
    /// Half-open intervals of possible Tree-relative starting addresses.
    starts: Vec<[usize; 2]>,
}

fn placement_observer(index: usize, first_save: usize, first_stage: usize, last_restore: usize, writes: bool) -> bool {
    (first_stage..=last_restore).contains(&index) || (writes && first_save < index && index < first_stage)
}

fn available_starts(
    capacity: usize, staged_words: usize, read_words: usize, source: usize,
    observers: impl Iterator<Item = (i64, i64)>,
) -> Vec<[usize; 2]> {
    let Some(last) = capacity.checked_sub(read_words) else { return Vec::new() };
    let end = last as i64 + 1;
    // A staged interval [start, start + width) touches a foreign [lo, hi)
    // exactly when start is in [lo - width + 1, hi).
    let mut blocked: Vec<_> = observers.map(|(lo, hi)| (lo - staged_words as i64 + 1, hi)).collect();
    blocked.push((source as i64 - read_words as i64 + 1, (source + read_words) as i64));
    blocked.sort_unstable();
    let mut cursor = 0;
    let mut free = Vec::new();
    for (lo, hi) in blocked {
        let (lo, hi) = (lo.clamp(0, end), hi.clamp(0, end));
        if lo > cursor {
            free.push([cursor as usize, lo as usize]);
        }
        cursor = cursor.max(hi);
    }
    if cursor < end {
        free.push([cursor as usize, end as usize]);
    }
    free
}

impl SsaTickTockKernelBuilder {
    /// Scan the actual checked source SSA for conservative destination families.
    /// Each proposed start still goes through ordinary config and emitter checks
    /// when its arm is built. Separate reports do not certify simultaneous moves.
    pub(crate) fn restored_packet_placement_windows(&self, program: &SsaProgram) -> Vec<RestoredPlacementWindows> {
        use std::collections::HashSet;

        let spec = &self.config.spec;
        let mut windows = Vec::new();
        for record in &spec.packet_records {
            let table = spec.packet_table(record);
            if !table.tree_resident_restore || table.relocated_restore() || record.lookup != RecordLookup::Mirrored
                || check_relocated_packet_readers(program, table).is_err()
            {
                continue;
            }
            let blocks: HashSet<_> = (0..table.stored_words()).step_by(VLEN)
                .map(|delta| MemLocation::block(MemRegion::Tree, (table.offset + delta) as i64, VLEN as u32))
                .collect();
            let table_store = |op: &SsaOp| op.opcode == Opcode::Vstore
                && op.mem_loc.is_some_and(|loc| blocks.contains(&loc));
            let (Some(first), Some(last)) = (
                program.ops.iter().position(table_store),
                program.ops.iter().rposition(table_store),
            ) else { continue };
            // Identify the original saved blocks by the actual covering restore's payload.
            // Their earliest snapshot is a conservative lower endpoint for all blocks.
            let saves: Option<Vec<_>> = blocks.iter().map(|&block| {
                let restore = program.ops.iter().rfind(|op| op.opcode == Opcode::Vstore && op.mem_loc == Some(block))?;
                let [Operand::VReg(address), Operand::VReg(saved)] = restore.srcs.as_slice() else { return None };
                program.ops[..first].iter().position(|op| op.opcode == Opcode::Vload
                    && op.dest == Some(*saved) && op.mem_loc == Some(block)
                    && op.srcs.as_slice() == [Operand::VReg(*address)])
            }).collect();
            let Some(first_save) = saves.and_then(|values| values.into_iter().min()) else { continue };
            let mut observers: Vec<_> = program.ops.iter().filter_map(|op| op.mem_loc)
                .filter(|loc| loc.region == MemRegion::Header).flat_map(header_tree_ranges).collect();
            for (index, op) in program.ops.iter().enumerate() {
                if !op.is_memory_op() {
                    continue;
                }
                let Some(loc) = op.mem_loc.filter(|&loc| {
                    region_contains_access(op.opcode, loc, spec.n_nodes, spec.batch_size)
                }) else {
                    observers.push((0, spec.n_nodes as i64));
                    break;
                };
                if !placement_observer(index, first_save, first, last, op.writes_memory())
                    || table_store(op) || (op.opcode == Opcode::Vload && loc == table.read_location())
                {
                    continue;
                }
                match loc.region {
                    MemRegion::Tree => observers.push(loc.word_range()),
                    MemRegion::SplitPacket { tree_start: lo, tree_end: hi, .. } => {
                        observers.push(MemLocation { offset: MemOffset::Range { lo, hi }, ..loc }.word_range());
                    }
                    MemRegion::TreeAndIndexTail => observers.push((0, spec.n_nodes as i64)),
                    _ => {}
                }
            }
            let read_words = table.read_end() - table.offset;
            let starts = available_starts(spec.n_nodes, table.stored_words(), read_words, table.offset, observers.into_iter());
            windows.push(RestoredPlacementWindows {
                depth: table.depth, source: table.offset, staged_words: table.stored_words(), read_words,
                first_stage_id: program.ops[first].id, starts,
            });
        }
        windows
    }

    /// Audit the actual original observers, including setup loads and full windows.
    pub(super) fn check_tree_packet_observers(&self, program: &SsaProgram) -> Result<(), String> {
        let ops = &program.ops;
        let mut borrows = Vec::new();
        for record in &self.config.spec.packet_records {
            let table = self.config.spec.packet_table(record);
            if let Some(lease) = record.tree_lease {
                borrows.push((vec![table.read_location()], lease.offset, lease.offset + table.tree_words()));
            } else if record.tree_resident_restore {
                borrows.push((vec![table.read_location()], table.offset, table.offset + table.stored_words()));
                if table.relocated_restore() {
                    let spec = &self.config.spec;
                    if let Some(op) = ops.iter().find(|op| op.is_memory_op() && !op.mem_loc.is_some_and(|loc| {
                        region_contains_access(op.opcode, loc, spec.n_nodes, spec.batch_size)
                    })) {
                        return Err(format!("relocated packet has an unproved memory region at op {}", op.id));
                    }
                    check_relocated_packet_readers(program, table)?;
                }
            }
        }
        if self.config.spec.two_hop_stored_prefix() {
            let readers = self.config.spec.packet_records.iter()
                .map(|record| self.config.spec.packet_table(record).read_location()).collect();
            let start = TerminalTwoHop::PREFIX_TREE_START;
            borrows.push((readers, start, start + TerminalTwoHop::PREFIX_TREE_WORDS));
        }
        let memory_ops: Vec<_> = ops.iter().filter_map(|op| op.mem_loc.map(|loc| (op, loc))).collect();
        for (readers, begin, end) in borrows {
            for offset in (begin..end).step_by(VLEN) {
                let block = MemLocation::block(MemRegion::Tree, offset as i64, VLEN as u32);
                let accesses: Vec<_> = memory_ops.iter().filter(|(_, loc)| loc.may_alias(&block)).collect();
                let exact_stores: Vec<_> = accesses.iter().filter(|(op, loc)| {
                    *loc == block && op.opcode == Opcode::Vstore
                }).collect();
                let [write, restore] = exact_stores.as_slice() else {
                    return Err(format!("tree packet block {offset} needs one covering write and restore"));
                };
                let [Operand::VReg(address), Operand::VReg(saved)] = restore.0.srcs.as_slice() else {
                    return Err(format!("tree packet restore {} has invalid operands", restore.0.id));
                };
                let Some((save, _)) = accesses.iter().find(|(op, loc)| {
                    *loc == block && op.opcode == Opcode::Vload && op.dest == Some(*saved)
                        && op.srcs.as_slice() == [Operand::VReg(*address)]
                }) else {
                    return Err(format!("tree packet restore {} has no matching save", restore.0.id));
                };
                if save.id >= write.0.id {
                    return Err(format!("tree packet save {} must precede staging", save.id));
                }
                for &(op, loc) in &accesses {
                    let in_metadata = write.0.id < op.id && op.id < restore.0.id;
                    let metadata_reader = readers.contains(loc) && op.opcode == Opcode::Vload;
                    if (metadata_reader && !in_metadata)
                        || (in_metadata && !metadata_reader)
                        || (save.id < op.id && op.id < write.0.id && op.writes_memory())
                    {
                        return Err(format!("tree packet block {offset} overlaps observer {} ({})",
                            op.id, op.opcode.as_str()));
                    }
                }
            }
        }
        let signed_tables: Vec<_> = self.config.spec.packet_records.iter()
            .map(|record| self.config.spec.packet_table(record))
            .filter(|table| table.signed_split().is_some())
            .collect();
        let packet_reads: Vec<_> = signed_tables.iter().map(|table| table.read_location()).collect();
        for table in signed_tables {
            let starts = table.scattered_starts().expect("validated split signed geometry");
            let blocks: std::collections::BTreeSet<_> = starts.iter()
                .flat_map(|&start| (0..table.stride()).map(move |field| (start as usize + field) / VLEN * VLEN))
                .map(|block| table.scattered_storage(block))
                .filter(|(region, _)| *region == MemRegion::Tree)
                .collect();
            for (_, offset) in blocks {
                let block = MemLocation::block(MemRegion::Tree, offset as i64, VLEN as u32);
                let covering: Vec<_> = memory_ops.iter().filter(|(op, loc)| {
                    op.writes_memory() && loc.may_alias(&block)
                }).collect();
                let [(store, location)] = covering.as_slice() else {
                    return Err(format!("split signed Tree block {offset} has competing stores"));
                };
                if *location != block || store.opcode != Opcode::Vstore {
                    return Err(format!("split signed Tree block {offset} has no exact covering VSTORE"));
                }
                for &(op, location) in &memory_ops {
                    if op.reads_memory() && location.may_alias(&block) {
                        let packet_read = op.opcode == Opcode::Vload && packet_reads.contains(&location);
                        if packet_read != (op.id > store.id) {
                            let round = op.source_info.as_ref().and_then(|source| source.round);
                            return Err(format!(
                                "split signed Tree block {offset} overlaps observer {} ({}, round {round:?}, {location:?})",
                                op.id, op.opcode.as_str(),
                            ));
                        }
                    }
                }
            }
        }
        Ok(())
    }

    pub(super) fn packet_storage_base(&self, region: MemRegion) -> VReg {
        if region == MemRegion::Tree {
            self.ctx.forest_p.unwrap()
        } else {
            self.ctx.idx_p.unwrap()
        }
    }

    fn read_packet_heap(
        &mut self, table: PacketTable, mut capture: impl FnMut(&mut Self, usize, VReg, VReg),
    ) {
        let parents = table.parents();
        let words = table.record_words() * parents;
        let forest = self.ctx.forest_p.unwrap();
        // Nodes at the packet depths form a contiguous band in heap order.
        // Each batch vector already materializes its offset. Reuse those scalars
        // for the packet addresses so only the band origin needs a flow slot.
        let band_start = table.heap_source_offset();
        let band = self.emit.emit_add_imm(forest, band_start as i64);
        for offset in (0..words).step_by(VLEN) {
            let tree_offset = (band_start + offset) as i64;
            let address = if offset == 0 {
                band
            } else {
                let off = self.emit.emit_const_choice(offset as i64);
                self.emit.emit_alu(Opcode::Add, band, off)
            };
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, tree_offset, VLEN as u32));
            let block = self.emit.emit_vload(address);
            capture(self, tree_offset as usize, address, block);
        }
    }

    pub(super) fn packet_heap_words(&mut self, table: PacketTable) -> Vec<VReg> {
        let mut words = Vec::with_capacity(table.record_words() * table.parents());
        self.read_packet_heap(table, |builder, _, _, block| {
            words.extend(builder.emit.decompose_vector(block));
        });
        words
    }

    pub(super) fn emit_stored_prefix_setup(&mut self, tables: &[PacketTable]) -> Vec<(usize, VReg, VReg)> {
        enum Field {
            Node(VReg),
            Prefix(usize),
        }
        let mut fields = (0..TerminalTwoHop::PREFIX_CELLS).map(|_| None).collect::<Vec<_>>();
        let mut saved = Vec::new();
        for &table in tables {
            let mut blocks = Vec::new();
            self.read_packet_heap(table, |_, offset, address, block| {
                blocks.push((offset, address, block));
            });
            let mut words = Vec::new();
            for (offset, address, block) in blocks {
                words.extend(self.emit.decompose_vector(block));
                if (TerminalTwoHop::PREFIX_TREE_START
                    ..TerminalTwoHop::PREFIX_TREE_START + TerminalTwoHop::PREFIX_TREE_WORDS).contains(&offset)
                {
                    saved.push((offset, address, block));
                }
            }

            for (ordinal, start) in table.terminal_starts().enumerate() {
                for role in 0..3 {
                    let cell = (start + table.field(role) as i64) as usize;
                    fields[cell] = Some(Field::Node(words[table.heap_offset(ordinal, role)]));
                }
                if table.depth == 7 {
                    let cell = (start + TerminalTwoHop::PREFIX_PORT as i64) as usize;
                    fields[cell] = Some(Field::Prefix(ordinal));
                }
            }
        }

        saved.sort_unstable_by_key(|(offset, _, _)| *offset);
        debug_assert_eq!(saved.len(), TerminalTwoHop::PREFIX_TREE_WORDS / VLEN);
        let forest = self.ctx.forest_p.unwrap();
        let tile_base: Vec<_> = (0..8)
            .map(|tile| {
                let offset = self.emit.emit_const_choice(507 + 64 * tile);
                self.emit.emit_alu(Opcode::Add, forest, offset)
            })
            .collect();
        let local: Vec<_> = (0..16).map(|i| self.emit.emit_const_choice(4 * i)).collect();
        let zero = self.zero_vreg.unwrap();
        let mask = self.ctx.stage5_xor_s.unwrap();
        let input_region = tables[0].region;
        let input = self.packet_storage_base(input_region);
        for (block, sources) in fields.chunks_exact(VLEN).enumerate() {
            let (packet, lanes) = self.emit.fresh_vector_group();
            for (source, lane) in sources.iter().zip(lanes) {
                match source {
                    Some(Field::Node(word)) => self.emit.emit_alu_into(Opcode::Xor, *word, mask, lane),
                    Some(Field::Prefix(rank)) => {
                        self.emit.emit_alu_into(Opcode::Add, tile_base[*rank / 16], local[*rank % 16], lane)
                    }
                    None => self.emit.emit_alu_into(Opcode::Add, zero, zero, lane),
                }
            }
            let word = block * VLEN;
            let (region, offset, address) = if word < TerminalTwoHop::PREFIX_TREE_WORDS {
                let (offset, address, _) = saved[word / VLEN];
                debug_assert_eq!(offset, TerminalTwoHop::PREFIX_TREE_START + word);
                (MemRegion::Tree, offset, address)
            } else {
                let offset = word - TerminalTwoHop::PREFIX_TREE_WORDS;
                let address = if offset == 0 {
                    input
                } else {
                    let distance = self.emit.emit_const_choice(offset as i64);
                    self.emit.emit_alu(Opcode::Add, input, distance)
                };
                (input_region, offset, address)
            };
            self.emit.set_next_mem_loc(MemLocation::block(region, offset as i64, VLEN as u32));
            self.emit.emit_vstore(address, packet);
        }
        saved
    }

    /// Build each aligned input block exactly once even when its lanes belong
    /// to different packet depths. InputStorage aliases both output arrays.
    pub(super) fn emit_terminal_two_hop_setup(&mut self, tables: &[PacketTable]) {
        let mut fields = vec![None; TerminalTwoHop::CELLS];
        for &table in tables {
            let heap = self.packet_heap_words(table);
            for (parent, start) in table.terminal_starts().enumerate() {
                for role in 0..3 {
                    fields[start as usize + table.field(role)] = Some(heap[table.heap_offset(parent, role)]);
                }
            }
        }
        let region = tables[0].region;
        let base = self.packet_storage_base(region);
        let mask = self.ctx.stage5_xor_s.unwrap();
        for (block, sources) in fields.chunks_exact(VLEN).enumerate() {
            let (packet, lanes) = self.emit.fresh_vector_group();
            for (source, lane) in sources.iter().zip(lanes) {
                self.emit.emit_alu_into(Opcode::Xor, source.expect("validated dense tile"), mask, lane);
            }
            let offset = (block * VLEN) as i64;
            let address = if offset == 0 {
                base
            } else {
                let off = self.emit.emit_const_choice(offset);
                self.emit.emit_alu(Opcode::Add, base, off)
            };
            self.emit.set_next_mem_loc(MemLocation::block(region, offset, VLEN as u32));
            self.emit.emit_vstore(address, packet);
        }
    }

    /// Emit after the input index loads. Fixed index-region stores acquire the
    /// necessary WAR/RAW/WAW edges against input reads, packet reads and final stores.
    pub(super) fn emit_packet_setup(&mut self, table: PacketTable) -> Vec<(usize, VReg, VReg)> {
        self.emit_packet_blocks(table, None, None)
    }

    /// The reread bank copies the fields already staged for the first visit.
    pub(super) fn emit_signed_revisit_setup(&mut self, table: PacketTable) -> Vec<(usize, VReg, VReg)> {
        let words = std::mem::take(&mut self.ctx.shallow_packet_words);
        debug_assert_eq!(words.len(), 24);
        self.emit_packet_blocks(table, Some(&words), None)
    }

    pub(super) fn emit_split_signed_setup(&mut self, table: PacketTable, captured_heap: &[VReg]) {
        self.emit_packet_blocks(table, None, Some(captured_heap));
    }

    fn emit_packet_blocks(
        &mut self,
        table: PacketTable,
        copied_fields: Option<&[VReg]>,
        captured_heap: Option<&[VReg]>,
    ) -> Vec<(usize, VReg, VReg)> {
        let forest = self.ctx.forest_p.unwrap();
        let mask = self.ctx.stage5_xor_s.unwrap();
        let target = table.anchor.filter(|anchor| !anchor.raw_tree).map(|anchor| {
            self.config.spec.packet_record_at(anchor.target_depth).unwrap()
        });

        let mut saved = Vec::with_capacity(table.tree_words() / VLEN);
        let heap_words = if let Some(captured) = captured_heap {
            captured.to_vec()
        } else if copied_fields.is_some() {
            Vec::new()
        } else if table.tree_resident_restore && !table.relocated_restore() {
            let mut words = Vec::with_capacity(table.stored_words());
            self.read_packet_heap(table, |builder, offset, address, block| {
                words.extend(builder.emit.decompose_vector(block));
                saved.push((offset, address, block));
            });
            words
        } else {
            self.packet_heap_words(table)
        };

        let mut setup_pointers = std::collections::BTreeMap::new();
        let shared_fields = table.shared.map(SharedRecord::field_map);
        for (offset, block_words) in table.setup_blocks() {
            let (packet_block, lanes) = self.emit.fresh_vector_group();
            for (i, lane) in lanes.iter().copied().enumerate() {
                let Some(word) = block_words[i] else {
                    self.emit.emit_alu_into(Opcode::Xor, mask, mask, lane);
                    continue;
                };
                if let Some(copied) = copied_fields {
                    self.emit.emit_alu_into(Opcode::Add, copied[word], self.zero_vreg.unwrap(), lane);
                    continue;
                }
                let parent = table.row_position(word / table.stride());
                let field = word % table.stride();
                let pointer = table.anchor.and_then(|anchor| anchor.target_child(field));
                if table.writes_through(word) {
                    let heap = (table.offset + word) as i64;
                    let address = self.emit.emit_add_imm(forest, heap);
                    self.emit.set_next_mem_loc(MemLocation::word_in(MemRegion::Tree, heap, heap + 1));
                    self.emit.emit_load_into(address, lane);
                } else if let Some(child) = pointer {
                    let anchor = table.anchor.expect("an address field belongs to an anchor");
                    let (region, offset) = if anchor.raw_tree {
                        (MemRegion::Tree, (1i64 << (table.depth + 2)) - 1 + (4 * parent + child) as i64)
                    } else {
                        let target = target.expect("validated anchor has a target packet table");
                        let (region, offset) = target.storage_at(target.stride() * target.row_position(4 * parent + child));
                        // A direct word is a numeric landmark one row beyond the last sibling.
                        // Its four nonzero displacements avoid an extra zero-vector supplier,
                        // and it can coincide with the next block's setup-store address.
                        let bias = if anchor.direct_words { target.signed_stride() } else { 0 };
                        (region, offset as i64 - target.read_prefix() as i64 + bias)
                    };
                    let mut source = self.packet_storage_base(region);
                    let mut increment = offset;
                    if anchor.chain_setup_offsets && parent != 0 {
                        // Clearing a set bit picks an earlier row a power-of-two distance away.
                        let prior = parent & (parent - 1);
                        if let Some(&(old_region, old_offset, old_pointer)) = setup_pointers.get(&(prior, child)) {
                            if old_region == region {
                                source = old_pointer;
                                increment = offset - old_offset;
                            }
                        }
                    }
                    let constant = self.emit.emit_const_choice(increment);
                    self.emit.emit_alu_into(Opcode::Add, source, constant, lane);
                    if anchor.share_staging_address && !anchor.raw_tree {
                        self.ctx.packet_staging_addresses.entry((anchor.target_depth, region, offset))
                            .or_insert(lane);
                    }
                    if anchor.chain_setup_offsets {
                        setup_pointers.insert((parent, child), (region, offset, lane));
                    }
                } else {
                    let record_word = if let Some(fields) = shared_fields {
                        fields.iter().position(|&slot| slot == field)
                    } else {
                        Some(table.fields.iter().position(|&slot| slot == field)
                            .unwrap_or(field % table.record_words()))
                    };
                    let node = record_word.map_or(mask, |word| heap_words[table.heap_offset(parent, word)]);
                    self.emit.emit_alu_into(Opcode::Xor, node, mask, lane);
                }
            }
            if copied_fields.is_none() && table.depth == 3 && (!self.config.spec.shallow_scratch_groups.is_empty()
                || self.config.spec.signed_revisit_table().is_some()) {
                self.ctx.shallow_packet_words.extend(lanes);
            }
            let (region, offset) = table.setup_block_location(offset);
            let base = self.packet_storage_base(region);
            // A split tree block's scalar address also serves a late restore.
            // Keep that lifetime off a lane of the source payload vector.
            let needs_snapshot = region == MemRegion::Tree
                && (table.tree_lease.is_some() || table.relocated_restore() || copied_fields.is_some());
            let supplied = if needs_snapshot {
                None
            } else {
                self.ctx.packet_staging_addresses.get(&(table.depth, region, offset as i64)).copied()
            };
            let address = if offset == 0 {
                base
            } else if let Some(address) = supplied {
                address
            } else {
                let off = self.emit.emit_const_choice(offset as i64);
                self.emit.emit_alu(Opcode::Add, base, off)
            };
            let location = MemLocation::block(region, offset as i64, VLEN as u32);
            // The original source band has already been saved. Other borrowed
            // destination blocks keep their entry contents until restoration.
            if needs_snapshot {
                self.emit.set_next_mem_loc(location);
                let original = self.emit.emit_vload(address);
                saved.push((offset, address, original));
            }
            self.emit.set_next_mem_loc(location);
            self.emit.emit_vstore(address, packet_block);
        }
        saved
    }

    pub(super) fn emit_tree_packet_restore(&mut self, saved: Vec<(usize, VReg, VReg)>) {
        for (offset, address, original) in saved {
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, offset as i64, VLEN as u32));
            self.emit.emit_vstore(address, original);
        }
    }

    /// Select one right half-anchor per lane. Each even lane writes its row
    /// at lane or lane-1, which picks source word zero or one. Later wide
    /// writes cannot hit that lane. Repair the odd lanes after the wide stores.
    pub(super) fn emit_packet_anchor_bank(&mut self, offset: usize, bit: VReg, rows: &[VReg]) -> VReg {
        self.emit_packet_child_bank(offset, bit, rows).0
    }

    pub(super) fn emit_packet_child_bank(&mut self, offset: usize, bit: VReg, rows: &[VReg]) -> (VReg, VReg) {
        let first = offset as i64 + 1;
        let (read_address, on, off) = self.packet_anchor_bank_addresses(offset);
        let route = self.emit.emit_vselect(bit, on, off);
        let chosen = self.emit.decompose_vector(route);
        let output = self.emit.vector_group_lanes[&on].clone();
        for lane in (0..VLEN).step_by(2) {
            self.emit.set_next_mem_loc(Self::anchor_bank_write(first, lane, VLEN as u32));
            self.emit.emit_vstore(chosen[lane], rows[lane]);
        }
        for lane in (1..VLEN).step_by(2) {
            let source = self.emit.vector_group_lanes[&rows[lane]][1];
            self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, first + lane as i64));
            self.emit.emit_store(output[lane], source);
        }
        for lane in (1..VLEN).step_by(2) {
            let source = self.emit.vector_group_lanes[&rows[lane]][0];
            self.emit.set_next_mem_loc(Self::anchor_bank_write(first, lane, 1));
            self.emit.emit_store(chosen[lane], source);
        }
        self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, first, VLEN as u32));
        (self.emit.emit_vload(read_address), route)
    }

    /// Transfer the ordinary four-field record through two aligned source
    /// views. The second path bit chooses the shift; the first bit gates the
    /// view starting at field 2. The even rows must finish in ascending order
    /// before the odd home words are repaired.
    pub(super) fn emit_paired_packet_anchor_bank(
        &mut self, offset: usize, first_bit: VReg, second_bit: VReg, rows: &[VReg], views: &[VReg],
        child_route: Option<(VReg, usize)>, demanded_views: bool,
    ) -> VReg {
        assert_eq!(rows.len(), VLEN);
        assert_eq!(views.len(), if demanded_views { 0 } else if child_route.is_some() { VLEN } else { VLEN / 2 });
        let first = offset as i64 + 1;
        let sink_offset = offset as i64 + 2 * VLEN as i64;
        let (read_address, on, off) = self.packet_anchor_bank_addresses(offset);
        let sink = self.emit.emit_add_imm(read_address, sink_offset - first);
        let sinks = self.emit.emit_vbroadcast(sink);
        let (route, original_lanes) = match child_route {
            Some((route, source)) if source == offset => (route, true),
            Some((route, source)) => {
                let delta = self.v_constant(offset as i64 - source as i64);
                (self.emit.emit_valu(Opcode::Add, route, delta), false)
            }
            None => (self.emit.emit_vselect(second_bit, on, off), false),
        };
        let alternate = self.emit.emit_vselect(first_bit, sinks, route);
        let alternate_home = self.emit.emit_vselect(first_bit, sinks, on);
        let chosen = if original_lanes {
            self.emit.vector_group_lanes[&route].clone()
        } else {
            self.emit.decompose_vector(route)
        };
        let alternate = self.emit.decompose_vector(alternate);
        let alternate_home = self.emit.decompose_vector(alternate_home);
        let homes = self.emit.vector_group_lanes[&on].clone();
        for lane in (0..VLEN).step_by(2) {
            let (primary, view) = if demanded_views {
                (rows[lane], rows[lane])
            } else if child_route.is_some() {
                (views[lane], views[lane + 1])
            } else {
                (rows[lane], views[lane / 2])
            };
            self.emit.set_next_mem_loc(Self::anchor_bank_write(first, lane, VLEN as u32));
            self.emit.emit_vstore_source(chosen[lane], primary, demanded_views.then_some(2));
            // The two bank starts and the separate eight-word sink fit within
            // this conservative footprint. Positive WAW edges preserve order.
            self.emit.set_next_mem_loc(MemLocation {
                region: MemRegion::Values,
                offset: MemOffset::Range { lo: first + lane as i64 - 1, hi: sink_offset + 1 },
                width: VLEN as u32,
            });
            self.emit.emit_vstore_source(alternate[lane], view, demanded_views.then_some(4));
        }
        for lane in (1..VLEN).step_by(2) {
            let fields = self.emit.vector_group_lanes[&rows[lane]].clone();
            let fields = &fields[if child_route.is_some() { 2 } else { 0 }..];
            let home = first + lane as i64;
            self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, home));
            self.emit.emit_store(homes[lane], fields[1]);
            self.emit.set_next_mem_loc(Self::anchor_bank_write(first, lane, 1));
            self.emit.emit_store(chosen[lane], fields[0]);
            self.emit.set_next_mem_loc(MemLocation {
                region: MemRegion::Values,
                offset: MemOffset::Pair { first: home, second: sink_offset },
                width: 1,
            });
            self.emit.emit_store(alternate_home[lane], fields[3]);
            self.emit.set_next_mem_loc(MemLocation::word_in(
                MemRegion::Values, home, sink_offset.max(first + Self::anchor_bank_false_offset(lane)) + 1,
            ));
            self.emit.emit_store(alternate[lane], fields[2]);
        }
        self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, first, VLEN as u32));
        self.emit.emit_vload(read_address)
    }

    fn packet_anchor_bank_addresses(&mut self, offset: usize) -> (VReg, VReg, VReg) {
        if let Some(&setup) = self.ctx.packet_anchor_bank_setup.get(&offset) {
            return setup;
        }
        let base = self.ctx.val_p.unwrap();
        let first = self.emit.emit_const_choice(offset as i64 + 1);
        let read_address = self.emit.emit_alu(Opcode::Add, base, first);
        let (on, true_lanes) = self.emit.fresh_vector_group();
        let (off, false_lanes) = self.emit.fresh_vector_group();
        for (lane, (on, off)) in true_lanes.into_iter().zip(false_lanes).enumerate() {
            let yes = self.emit.emit_const_choice(lane as i64);
            let no = self.emit.emit_const_choice(Self::anchor_bank_false_offset(lane));
            self.emit.emit_alu_into(Opcode::Add, read_address, yes, on);
            self.emit.emit_alu_into(Opcode::Add, read_address, no, off);
        }
        let setup = (read_address, on, off);
        self.ctx.packet_anchor_bank_setup.insert(offset, setup);
        setup
    }

    fn anchor_bank_false_offset(lane: usize) -> i64 {
        if lane % 2 == 0 { lane as i64 - 1 } else { 14 + (lane / 2) as i64 }
    }

    fn anchor_bank_write(first: i64, lane: usize, width: u32) -> MemLocation {
        MemLocation {
            region: MemRegion::Values,
            offset: MemOffset::Pair { first: first + lane as i64, second: first + Self::anchor_bank_false_offset(lane) },
            width,
        }
    }
}

#[cfg(test)]
mod tree_span_tests {
    use super::*;

    #[test]
    fn sparse_pitch_separates_row_fields_and_vector_windows() {
        let sparse = PacketTable {
            depth: 3,
            sparse_pitch: Some(20),
            ..table(240, MemRegion::InputStorage { batch_size: 256 }, None)
        };
        assert_eq!(sparse.stride(), 3);
        assert_eq!(sparse.pitch(), 20);
        assert_eq!(sparse.stored_words(), 24);
        assert_eq!(sparse.storage_at(5).1, 262);
        assert_eq!(sparse.read_end(), 388);
        assert_eq!(sparse.read_location().word_range(), (240, 388));
        let read = sparse.read_location();
        let gap = MemLocation::block(MemRegion::Values, 0, 4);
        let first_values_lane = MemLocation::word(MemRegion::Values, 4);
        assert!(!read.may_alias(&gap) && !gap.may_alias(&read));
        assert!(read.may_alias(&first_values_lane) && first_values_lane.may_alias(&read));
        let interleaved = MemLocation { offset: MemOffset::Strided { first: 248, pitch: 20, count: 8 }, ..read };
        assert!(!read.may_alias(&interleaved) && !interleaved.may_alias(&read));
        let overlapping = MemLocation { offset: MemOffset::Strided { first: 247, pitch: 20, count: 1 }, ..read };
        assert!(read.may_alias(&overlapping) && overlapping.may_alias(&read));
        let blocks = sparse.setup_blocks();
        assert_eq!(blocks.iter().map(|(offset, _)| *offset).collect::<Vec<_>>(), [240, 256, 280, 296, 320, 336, 360, 376]);
        assert_eq!(blocks[1].1, [None, None, None, None, Some(3), Some(4), Some(5), None]);

        let dense = PacketTable { pad_stride: Some(5), ..table(80, MemRegion::Indices, None) };
        assert!(!sparse.setup_overlaps(dense));
        let dense = PacketTable { offset: 81, ..dense };
        assert!(sparse.setup_overlaps(dense), "padded dense write reaches the first sparse row");
        let gap = PacketTable { depth: 0, ..table(248, MemRegion::Indices, None) };
        assert!(!sparse.setup_overlaps(gap));
    }

    #[test]
    fn packet_start_windows_respect_staged_lifetimes_and_full_read_extent() {
        let source = 7;
        let windows = available_starts(2047, 24, 29, source, [(511, 1023), (1023, 2047)].into_iter());
        assert_eq!(windows, vec![[36, 488]]);
        let observers = [(31, 127), (127, 511), (511, 2047)];
        assert!(available_starts(2047, 24, 29, source, observers.into_iter()).is_empty());
        assert_eq!(available_starts(127, 24, 29, source, std::iter::empty()), vec![[36, 99]]);
    }

    #[test]
    fn placement_windows_respect_both_headers_and_snapshot_writes() {
        // Absolute word 49 is Tree+42 or Tree+41. A one-word lease at either start conflicts.
        let absolute = MemLocation::block(MemRegion::Header, 49, 1);
        let starts = available_starts(80, 1, 1, 0, header_tree_ranges(absolute).into_iter());
        assert_eq!(starts, vec![[1, 41], [43, 80]]);
        assert!(placement_observer(5, 3, 7, 12, true));
        assert!(!placement_observer(5, 3, 7, 12, false));
        assert!(!placement_observer(2, 3, 7, 12, true));
        assert!(placement_observer(8, 3, 7, 12, false));
    }

    #[test]
    fn discovery_excludes_global_header_and_early_write_on_emitted_memory_ops() {
        use crate::kernel_builder::{KernelConfig, SsaEmitContext};

        let mut config = KernelConfig::new(9, 1023, 256, 5);
        config.spec.index_form = crate::kernel_builder::config::IndexForm::Mirrored;
        config.spec.cached_select = crate::kernel_builder::config::CachedSelect::Bits;
        config.spec.tree_reduce_max_depth = 2;
        let record: PacketRecord = serde_json::from_value(serde_json::json!({
            "depth": 3, "offset": 0, "fields": [2, 0, 1], "tree_resident": 7, "tree_resident_restore": true,
        })).unwrap();
        let table = config.spec.packet_table(&record);
        config.spec.packet_records.push(record);
        let builder = SsaTickTockKernelBuilder::new(config);
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let saved: Vec<_> = (0..table.stored_words()).step_by(VLEN).map(|delta| {
            let offset = (table.offset + delta) as i64;
            let address = emit.emit_add_imm(zero, offset);
            let loc = MemLocation::block(MemRegion::Tree, offset, VLEN as u32);
            emit.set_next_mem_loc(loc);
            let value = emit.emit_vload(address);
            (loc, address, value)
        }).collect();
        let early = MemLocation::word(MemRegion::Tree, 200);
        emit.set_next_mem_loc(early);
        emit.emit_store(zero, zero);
        for &(loc, addr, value) in &saved {
            emit.set_next_mem_loc(loc);
            emit.emit_vstore(addr, value);
        }
        emit.set_next_mem_loc(table.read_location());
        let packet = emit.emit_vload(zero);
        emit.decompose_vector(packet);
        for &(loc, addr, value) in &saved {
            emit.set_next_mem_loc(loc);
            emit.emit_vstore(addr, value);
        }
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 108));
        emit.emit_load(zero);
        let program = SsaProgram {
            ops: emit.ops, vreg_def: emit.vreg_def, vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives, zero_vreg: Some(zero), vector_group_lanes: emit.vector_group_lanes,
        };
        let windows = builder.restored_packet_placement_windows(&program);
        assert_eq!(windows.len(), 1);
        let admits = |start| windows[0].starts.iter().any(|&[lo, hi]| lo <= start && start < hi);
        // Header word 108 is Tree+100 or Tree+101. At either extreme only one ABI collides.
        assert!(admits(76) && admits(102));
        assert!(!admits(77) && !admits(101));
        // A foreign write between the source saves and first stage blocks a 24-word lease.
        assert!(admits(176) && admits(201));
        assert!(!admits(177) && !admits(200));
    }

    #[test]
    fn relocated_packet_checks_scalar_and_full_vector_tail_reads() {
        use crate::kernel_builder::SsaEmitContext;

        let table = PacketTable {
            depth: 3,
            tree_resident_restore: true,
            ..table(600, MemRegion::Tree, None)
        };
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let address = emit.emit_add_imm(zero, 600);
        let packets: [VReg; VLEN / 2] = std::array::from_fn(|_| {
            emit.set_next_mem_loc(table.read_location());
            let packet = emit.emit_vload(address);
            emit.decompose_vector(packet);
            packet
        });
        let [first, ..] = packets;
        let fields = emit.vector_group_lanes[&first].clone();
        let predicate = emit.emit_vbroadcast(zero);
        emit.emit_alu(Opcode::Xor, fields[2], zero);
        emit.emit_demanded_packet_select(predicate, packets, 0, false);
        let mut program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: Some(zero),
            vector_group_lanes: emit.vector_group_lanes,
        };
        check_relocated_packet_readers(&program, table).unwrap();
        let location = program.ops[0].mem_loc;
        program.ops[0].mem_loc = Some(MemLocation::word(MemRegion::Header, 7 + table.offset as i64));
        assert!(check_relocated_packet_readers(&program, table).unwrap_err().contains("header access"));
        program.ops[0].mem_loc = location;

        let consumer = program.ops.len() - 2;
        program.ops[consumer].srcs[0] = Operand::VReg(fields[3]);
        assert!(check_relocated_packet_readers(&program, table).unwrap_err().contains("trailing packet word"));
        program.ops[consumer].srcs[0] = Operand::VReg(fields[2]);
        *program.ops.last_mut().unwrap().srcs.last_mut().unwrap() = Operand::Imm(2);
        assert!(check_relocated_packet_readers(&program, table).unwrap_err().contains("unstaged words"));
        program.ops.last_mut().unwrap().opcode = Opcode::Vselect;
        assert!(check_relocated_packet_readers(&program, table).unwrap_err().contains("packet select"));
    }

    #[test]
    fn signed_revisit_places_every_payload_in_four_saved_blocks() {
        let record: PacketRecord = serde_json::from_value(serde_json::json!({
            "depth": 3, "offset": 0, "fields": [2, 0, 1], "signed_revisit_tree_offset": 72
        })).unwrap();
        let table = record.signed_revisit_table(256).unwrap();
        let starts = table.scattered_starts().unwrap();
        assert_eq!(starts, vec![72, 78, 75, 84, 87, 93, 90, 99]);
        let mut payload_words = std::collections::BTreeSet::new();
        for address in starts {
            for word in address..address + 3 {
                assert!((72..104).contains(&word));
                assert!(payload_words.insert(word));
            }
        }
        assert_eq!(payload_words.len(), 24);
        assert_eq!(table.read_location().word_range(), (72, 107));
    }

    #[test]
    fn terminal_two_hop_keeps_fixed_ports_and_covers_the_input_tile() {
        let mut cells = Vec::new();
        for tile in 0..8 {
            let root = (tile * 63 + 30) as i64;
            assert_eq!(TerminalTwoHop::start(3, tile), root);
            cells.extend(root..root + 3);
            for (parent, hop) in [24, -24, 9, -9].into_iter().enumerate() {
                let first = root + hop;
                assert_eq!(TerminalTwoHop::start(5, tile * 4 + parent), first);
                cells.extend(first..first + 3);
                for (child, hop) in [-3, -6, 3, 6].into_iter().enumerate() {
                    let second = first + hop;
                    assert_eq!(TerminalTwoHop::start(7, tile * 16 + parent * 4 + child), second);
                    cells.extend(second..second + 3);
                }
            }
        }
        cells.sort_unstable();
        assert_eq!(cells, (0..504).collect::<Vec<_>>());
    }

    #[test]
    fn stored_prefix_read_includes_tree_tail_and_excludes_value_bank() {
        use crate::kernel_builder::memory_contract::test_ops::op;
        use crate::kernel_builder::memory_deps::compute_memory_dependencies;
        use crate::types::{MemEdgeKind, Operand, VReg};

        let table = PacketTable {
            depth: 7,
            fields: TerminalTwoHop::PREFIX_FIELDS,
            terminal_two_hop: true,
            two_hop_stored_prefix: true,
            ..table(0, MemRegion::InputStorage { batch_size: 256 }, None)
        };
        let read = table.read_location();
        assert_eq!(TerminalTwoHop::prefix_start(7, 37), TerminalTwoHop::PREFIX_TREE_WORDS as i64 - 4);
        let address = Operand::VReg(VReg::scalar(1));
        let scalar = Operand::VReg(VReg::scalar(2));
        let value_bank = MemLocation::block(MemRegion::Values, 248, VLEN as u32);
        assert!(read.may_alias(&MemLocation::word(MemRegion::Tree, 7)));
        assert!(!read.may_alias(&value_bank));
        for word in 2043..2047 {
            let tail = MemLocation::word(MemRegion::Tree, word);
            let mut ops = [
                op(0, Opcode::Store, None, vec![address.clone(), scalar.clone()], tail),
                op(1, Opcode::Vstore, None, vec![address.clone(), Operand::VReg(VReg::vector(3))], value_bank),
                op(2, Opcode::Vload, Some(VReg::vector(4)), vec![address.clone()], read),
            ];
            compute_memory_dependencies(&mut ops).unwrap();
            assert_eq!(ops[2].mem_deps, vec![(0, MemEdgeKind::Raw)], "tree word {word}");
        }
    }

    fn table(offset: usize, region: MemRegion, tree_lease: Option<TreePacketLease>) -> PacketTable {
        PacketTable {
            depth: 5, levels: 2, offset, aligned: false, reverse_rows: false, unit_carry: false, fields: [0, 1, 2], region,
            lookbehind: false, anchor: None, shared: None, tree_lease, tree_resident_restore: false, pad_stride: None, sparse_pitch: None, bilinear: None, signed_product: None, terminal_two_hop: false, two_hop_stored_prefix: false,
        }
    }

    /// A tree-resident table and another table's tree lease are compared (the check used to
    /// compare leases with leases only).
    #[test]
    fn test_tree_resident_span_meets_a_tree_lease() {
        let resident = table(0, MemRegion::Tree, None);
        let (lo, hi) = resident.tree_word_span().unwrap();
        assert_eq!(lo, 0);
        assert!(hi >= resident.stored_words());
        let inside = TreePacketLease { offset: hi - 1, first_parent: 4, tree_first: true };
        let leased = table(0, MemRegion::InputStorage { batch_size: 256 }, Some(inside));
        let (a, b) = leased.tree_word_span().unwrap();
        assert!(a < hi && lo < b, "spans [{lo}, {hi}) and [{a}, {b}) must meet");
        let past = TreePacketLease { offset: hi, ..inside };
        let (a, _) = table(0, MemRegion::InputStorage { batch_size: 256 }, Some(past)).tree_word_span().unwrap();
        assert!(a >= hi);
        assert_eq!(table(0, MemRegion::InputStorage { batch_size: 256 }, None).tree_word_span(), None);
    }
}
