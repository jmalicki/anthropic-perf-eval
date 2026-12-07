"""Replay source-bound launch geometry without loading OR-Tools in pytest."""

from pathlib import Path
import subprocess
import sys


def test_source_geometry_and_mask_receipt():
    root = Path(__file__).resolve().parents[1]
    program = """
import copy, json, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path[:0] = [str(root / 'packages/cpsat_lab'), str(root / 'docs/research/native-proof-strength')]
from endpoint import read_model
from reduced_launch_vector_price import construct
receipt = json.loads((root / 'docs/research/native-proof-strength/reduced-launch-vector-price-receipt.json').read_text())
raw = read_model(root / 'docs/research/reduced-choice-clock/source.pb.gz')
_, audit = construct(raw, receipt['masks'])
assert audit == receipt['audit']
assert audit['rhs'] == 182 and audit['vector_tail_latest'] == 'M-2'
bad = copy.deepcopy(receipt['masks'])
bad['masks'][0]['bound'] -= 1
try:
    construct(raw, bad)
except ValueError:
    pass
else:
    raise RuntimeError('mutated mask proof was accepted')
coherent = copy.deepcopy(receipt['masks'])
for row in coherent['masks']:
    row['incumbent'] -= 143
    row['bound'] -= 143
try:
    construct(raw, coherent)
except ValueError:
    pass
else:
    raise RuntimeError('coherently forged mask maxima were accepted')
"""
    subprocess.run([sys.executable, "-c", program, str(root)], cwd=root, check=True)
