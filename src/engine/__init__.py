"""Module 4: Deterministic V2 Legalizer, Impedance + IPC Power Calculators, V2 Geometry, and EDA Writeback Engine."""

from .executor import EngineExecutionResult, LayoutEngineExecutor
from .impedance_calc import DiffImpedanceRule, ImpedancePlan, classify_diff_pair_protocol, compute_impedance_plan
from .legalizer import DeterministicLegalizer, LegalizedLayout, LegalizerDiagnostics, PlacedComponent
from .power_calc import PowerNetPlan, compute_ipc_trace_width_mm, compute_pad_safe_escape_mm, compute_power_net_plans
from .v2_geometry import V2GeometryBundle, build_v2_geometry_bundle

__all__ = [
    "DeterministicLegalizer",
    "LegalizedLayout",
    "LegalizerDiagnostics",
    "PlacedComponent",
    "ImpedancePlan",
    "DiffImpedanceRule",
    "classify_diff_pair_protocol",
    "compute_impedance_plan",
    "PowerNetPlan",
    "compute_ipc_trace_width_mm",
    "compute_pad_safe_escape_mm",
    "compute_power_net_plans",
    "V2GeometryBundle",
    "build_v2_geometry_bundle",
    "LayoutEngineExecutor",
    "EngineExecutionResult",
]
