#!/usr/bin/env python3
"""Entry point for the Unreal Project Brain GUI app (Part 1).

Usage:
    python main_gui.py [--db path/to/UnrealProjectBrain.db]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from unreal_project_brain.gui import main

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=None)
    args = parser.parse_args()
    raise SystemExit(main(args.db))
