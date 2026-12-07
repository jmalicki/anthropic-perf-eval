#!/bin/sh
set -eu
out="$1"
shift
mkdir -p "$out"
python generate_ssa_kernel.py \
    --index-form mirrored --select-bit-source path --merge-hash-stages --cached-select bits-flow \
    --execution-contract graded --memory-contract frame-preserving --use-greedy \
    --greedy-priority wavefront --greedy-barriers none --greedy-groups-in-flight 32 \
    --greedy-stagger-cycles 9 --greedy-load-priority final-last \
    --pressure-inflation-threshold 0.95 --greedy-split-shift \
    --packet-groups 32 --packet-levels 3 --packet-layout child-first --shallow-packet-groups 32 32 \
    --deep-pointer-mode window-flow --packet-address-flow-bias \
    --packet-address-reuse-prefix 0 0 0 0 0 32 0 0 32 0 0 0 0 0 0 0 \
    --packet-grandchild-shared-sink --relax-dead-sink-waw \
    --transform cancel-xor-masks --transform coalesce-loads --transform pure-cse \
    --transform affine-packet-address --transform packet-grandchild-bank \
    --transform pack-xor-strided --transform pack-xor --transform vector-constants \
    --transform hash-tail-fold --transform header-read --transform pointer-increments \
    --output-json "$out/ssa.json" --save-kernel "$out/kernel.json" "$@" > "$out/build.log" 2>&1
