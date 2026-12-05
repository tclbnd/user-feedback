"""Speculative decoding verifier and adaptive window state machine."""

from .decoder import run_operations, simulate_speculative

__all__ = ["simulate_speculative", "run_operations"]
