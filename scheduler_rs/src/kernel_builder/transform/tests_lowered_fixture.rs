//! Replay supported lowered test operations with simultaneous reads in each bundle.

pub(crate) fn replay_lowered_fixture(ops: &[crate::types::Op], memory: &mut [u32]) {
    use crate::types::{Engine, SlotVal, VLEN};
    use std::collections::BTreeMap;

    let mut bundles = BTreeMap::<_, Vec<_>>::new();
    for op in ops {
        bundles.entry(op.cycle).or_default().push(op);
    }
    let mut scratch = vec![0u32; crate::kernel_builder::config::SCRATCH_SIZE];
    for bundle in bundles.values() {
        let input = scratch.clone();
        let previous_memory = memory.to_vec();
        for op in bundle {
            let SlotVal::Str(name) = &op.slot[0] else { panic!("missing opcode") };
            let arg = |i| match op.slot[i] {
                SlotVal::Int(x) => x as usize,
                _ => panic!("expected operand"),
            };
            let d = arg(1);
            let lanes = if op.engine == Engine::Valu || matches!(name.as_str(), "vload" | "vselect" | "vstore") {
                VLEN
            } else {
                1
            };
            for lane in 0..lanes {
                let value = match name.as_str() {
                    "const" => arg(2) as u32,
                    "load" | "vload" => previous_memory[input[arg(2)] as usize + lane],
                    "vbroadcast" => input[arg(2)],
                    "+" => input[arg(2) + lane].wrapping_add(input[arg(3) + lane]),
                    "-" => input[arg(2) + lane].wrapping_sub(input[arg(3) + lane]),
                    "*" => input[arg(2) + lane].wrapping_mul(input[arg(3) + lane]),
                    "&" => input[arg(2) + lane] & input[arg(3) + lane],
                    "|" => input[arg(2) + lane] | input[arg(3) + lane],
                    "<" => u32::from(input[arg(2) + lane] < input[arg(3) + lane]),
                    "==" => u32::from(input[arg(2) + lane] == input[arg(3) + lane]),
                    "<<" => input[arg(2) + lane].checked_shl(input[arg(3) + lane]).unwrap_or(0),
                    ">>" => input[arg(2) + lane].checked_shr(input[arg(3) + lane]).unwrap_or(0),
                    "^" => input[arg(2) + lane] ^ input[arg(3) + lane],
                    "multiply_add" => {
                        input[arg(2) + lane].wrapping_mul(input[arg(3) + lane]).wrapping_add(input[arg(4) + lane])
                    }
                    "add_imm" => input[arg(2)].wrapping_add(arg(3) as u32),
                    "select" | "vselect" => {
                        let src = if input[arg(2) + lane] != 0 { arg(3) } else { arg(4) };
                        input[src + lane]
                    }
                    "store" | "vstore" => {
                        memory[input[d] as usize + lane] = input[arg(2) + lane];
                        continue;
                    }
                    _ => panic!("unexpected lowered fixture instruction {name}"),
                };
                scratch[d + lane] = value;
            }
        }
    }
}
