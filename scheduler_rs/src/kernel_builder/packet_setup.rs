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
}

#[derive(Clone, Copy, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PacketAnchor {
    pub field: usize,
    pub target_depth: usize,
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
            depth: self.depth, levels: 2, offset: self.offset, aligned: false,
            fields: self.fields, anchor: self.anchor, lookbehind: self.lookbehind,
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
        (1 << self.levels) - 1
    }

    pub fn stride(self) -> usize {
        if self.aligned { VLEN } else { self.record_words() + usize::from(self.anchor.is_some()) }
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
        self.offset + self.stored_words() - self.stride() + VLEN - self.read_prefix()
    }

    pub fn read_location(self) -> MemLocation {
        let lo = (self.offset - self.read_prefix()) as i64;
        MemLocation {
            region: self.region,
            offset: MemOffset::Range {
                lo,
                hi: lo + ((self.parents() - 1) * self.stride()) as i64 + 1,
            },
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
        self.fields.get(role).copied().unwrap_or(role)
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

        for offset in (0..table.stored_words()).step_by(VLEN) {
            let (packet_block, lanes) = self.emit.fresh_vector_group();
            for (i, lane) in lanes.into_iter().enumerate() {
                let word = offset + i;
                let parent = word / table.stride();
                let field = word % table.stride();
                if let Some(target) = target.filter(|_| table.anchor.unwrap().field == field) {
                    // The rightmost depth-(d+2) descendant is the zero digit
                    // of the two complemented path bits. Keep its actual address.
                    let offset = target.offset + target.stride() * (4 * parent + 3) - target.read_prefix();
                    let constant = self.emit.emit_const_choice(offset as i64);
                    self.emit.emit_alu_into(Opcode::Add, indices, constant, lane);
                } else {
                    let record_word = table.fields.iter().position(|&slot| slot == field)
                        .unwrap_or(field % table.record_words());
                    let heap_offset = table.heap_offset(parent, record_word);
                    self.emit.emit_alu_into(Opcode::Xor, heap_words[heap_offset], mask, lane);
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
