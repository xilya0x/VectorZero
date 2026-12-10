#!/usr/bin/env python3
"""Prepare a ready YOLOv8n model for VectorZero (Windows / macOS / Linux).

The same work can be started from the app: Model → Download model.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from model_fetch import prepare_model  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--coco", action="store_true")
    p.add_argument("--skip-quant", action="store_true")
    args = p.parse_args()
    try:
        prepare_model(coco=args.coco, skip_quant=args.skip_quant, install_deps=True, on_log=print)
        print("\nDone. Start: python main.py")
        return 0
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
