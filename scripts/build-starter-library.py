#!/usr/bin/env python3
"""Package an exact contiguous measured replay; never dispatch cloud compute."""
from pathlib import Path
import argparse
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.library import build_library
from backend.store import Store

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--store", type=Path, default=Path(".atelier"))
parser.add_argument("--run", required=True, help="Original completed measured run UUID")
parser.add_argument("--target", required=True, choices=["1UBQ", "3DMV", "1M47"])
parser.add_argument("--output", type=Path, default=Path("references/library"))
parser.add_argument("--frames", type=int, default=400)
parser.add_argument("--end-seq", type=int)
args = parser.parse_args()
print(json.dumps(build_library(Store(args.store), args.run, args.target, args.output, args.frames, args.end_seq), indent=2))
