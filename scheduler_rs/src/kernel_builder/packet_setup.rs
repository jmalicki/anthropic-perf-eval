//! Materialize subtree records in consumed index memory.

use crate::types::{MemLocation, MemOffset, MemRegion, Opcode, VLEN};

use super::tick_tock_ssa::SsaTickTockKernelBuilder;

#[derive(Clone, Copy)]
pub(super) struct PacketTable {
    pub depth: usize,
    pub levels: usize,
    pub offset: usize,
    pub aligned: bool,
    /// Explicit physical slots for the parent, left child and right child.
    pub fields: [usize; 3],
    pub region: MemRegion,
    pub lookbehind: bool,
    pub anchor: Option<PacketAnchor>,
    pub shared: Option<SharedRecord>,
}

#[derive(Clone, Copy, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PacketAnchor {
    pub field: usize,
    pub target_depth: usize,
    /// Store all four target addresses in ordinary child order.
    #[serde(default)]
    pub per_descendant: bool,
}

impl PacketAnchor {
    pub(super) fn width(self) -> usize {
        if self.per_descendant { 4 } else { 1 }
    }
}

/// A four-level payload with a common parent window and an affine
/// second lookup. Descendants are in ordinary left-to-right tree order.
#[derive(Clone, Copy, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SharedRecord {
    pub row_words: usize,
    pub legacy_start: usize,
    pub starts: [usize; 4],
    pub digit_stride: [usize; 2],
    pub parent_fields: [usize; 3],
    pub descendant_fields: [[usize; 3]; 4],
}

impl SharedRecord {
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

    pub(super) fn validate(self) -> bool {
        if !(15..=32).contains(&self.row_words)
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
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, serde::Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum RecordLookup {
    #[default]
    Mirrored,
    Anchor,
}

impl PacketRecord {
    pub(super) fn table(&self, batch_size: usize) -> PacketTable {
        PacketTable {
            depth: self.depth, levels: if self.shared.is_some() { 3 } else { 2 }, offset: self.offset, aligned: false,
            fields: self.fields, anchor: self.anchor, shared: self.shared, lookbehind: self.lookbehind,
            region: if self.lease_values { MemRegion::InputStorage { batch_size } } else { MemRegion::Indices },
        }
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
    fn parents(self) -> usize {
        1 << self.depth
    }

    fn record_words(self) -> usize {
        if self.shared.is_some() { 15 } else { (1 << self.levels) - 1 }
    }

    pub fn stride(self) -> usize {
        if let Some(layout) = self.shared {
            layout.row_words
        } else if self.aligned {
            VLEN
        } else {
            self.record_words() + self.anchor.map_or(0, PacketAnchor::width)
        }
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

    pub fn read_end(self) -> usize {
        if self.shared.is_some() {
            self.offset + self.stored_words()
        } else {
            self.offset + self.stored_words() - self.stride() + VLEN - self.read_prefix()
        }
    }

    pub fn read_location(self) -> MemLocation {
        let lo = self.start_offset() as i64;
        MemLocation {
            region: self.region,
            offset: MemOffset::Range {
                lo,
                hi: lo + ((self.parents() - 1) * self.stride()) as i64 + 1,
            },
            width: VLEN as u32,
        }
    }

    pub(super) fn start_offset(self) -> usize {
        self.offset + self.shared.map_or(0, |layout| layout.legacy_start) - self.read_prefix()
    }

    pub(super) fn shared_read_location(self, layout: SharedRecord) -> MemLocation {
        let lo = self.offset + layout.starts[0];
        let hi = self.offset + (self.parents() - 1) * self.stride() + layout.starts[3] + 1;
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

impl SsaTickTockKernelBuilder {
    /// Emit after the input index loads. Fixed index-region stores acquire the
    /// necessary WAR/RAW/WAW edges against input reads, packet reads and final stores.
    pub(super) fn emit_packet_setup(&mut self, table: PacketTable) {
        let parents = table.parents();
        let words = table.record_words() * parents;
        let forest = self.ctx.forest_p.unwrap();
        let indices = self.ctx.idx_p.unwrap();
        let mask = self.ctx.stage5_xor_s.unwrap();
        let target = table.anchor.map(|anchor| {
            self.config.spec.packet_record_at(anchor.target_depth).unwrap()
        });

        // Nodes at the packet depths form a contiguous band in heap order.
        let mut heap_words = Vec::with_capacity(words);
        // Each batch vector already materializes its offset. Reuse those scalars
        // for the packet addresses so only the band origin needs a flow slot.
        let band = self.emit.emit_add_imm(forest, (parents - 1) as i64);
        for offset in (0..words).step_by(VLEN) {
            let tree_offset = (parents - 1 + offset) as i64;
            let address = if offset == 0 {
                band
            } else {
                let off = self.emit.emit_const_choice(offset as i64);
                self.emit.emit_alu(Opcode::Add, band, off)
            };
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, tree_offset, VLEN as u32));
            let block = self.emit.emit_vload(address);
            heap_words.extend(self.emit.decompose_vector(block));
        }

        let shared_fields = table.shared.map(SharedRecord::field_map);
        for offset in (0..table.stored_words()).step_by(VLEN) {
            let (packet_block, lanes) = self.emit.fresh_vector_group();
            for (i, lane) in lanes.into_iter().enumerate() {
                let word = offset + i;
                let parent = word / table.stride();
                let field = word % table.stride();
                let pointer = table.anchor.and_then(|anchor| {
                    let slot = field.checked_sub(anchor.field)?;
                    (slot < anchor.width()).then_some(if anchor.per_descendant { slot } else { 3 })
                });
                if let Some((target, child)) = target.zip(pointer) {
                    let offset = target.start_offset() + target.stride() * (4 * parent + child);
                    let constant = self.emit.emit_const_choice(offset as i64);
                    self.emit.emit_alu_into(Opcode::Add, indices, constant, lane);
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
            let offset = offset + table.offset;
            let address = if offset == 0 {
                indices
            } else {
                let off = self.emit.emit_const_choice(offset as i64);
                self.emit.emit_alu(Opcode::Add, indices, off)
            };
            self.emit.set_next_mem_loc(MemLocation::block(table.region, offset as i64, VLEN as u32));
            self.emit.emit_vstore(address, packet_block);
        }
    }
}
