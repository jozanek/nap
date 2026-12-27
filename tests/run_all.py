"""Run all tests, including the slow end-to-end tests (they need macOS, Swift, Rust and the network).

usage: python3 tests/run_all.py
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["NAP_SLOW"] = "1"
sys.path.insert(0, ROOT)

suite = unittest.defaultTestLoader.discover(os.path.join(ROOT, "tests"), top_level_dir=ROOT)
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
