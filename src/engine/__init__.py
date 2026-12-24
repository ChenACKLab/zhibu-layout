"""Module 4: Deterministic multi-side/multi-layer legalizer, EDA writer, autorouter, and copper pour."""

from .executor import EngineExecutionResult, LayoutEngineExecutor
from .legalizer import DeterministicLegalizer, LegalizedLayout, LegalizerDiagnostics, PlacedComponent

__all__ = [
    "DeterministicLegalizer",
    "EngineExecutionResult",
    "LayoutEngineExecutor",
    "LegalizedLayout",
    "LegalizerDiagnostics",
    "PlacedComponent",
]
