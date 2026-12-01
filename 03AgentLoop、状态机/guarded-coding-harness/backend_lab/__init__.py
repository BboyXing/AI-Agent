"""Interactive backend learning lab for the guarded coding harness."""

from .lab import SCENARIOS, LabError, explain_scenario, inspect_scenario, run_scenario

__all__ = [
    "SCENARIOS",
    "LabError",
    "explain_scenario",
    "inspect_scenario",
    "run_scenario",
]
