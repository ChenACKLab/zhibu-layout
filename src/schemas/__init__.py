"""Core JSON data contracts (single source of truth for zhibu-layout)."""

from __future__ import annotations

import json
from pathlib import Path

from .board_context import BoardContext
from .engineering_profile import EngineeringProfile, load_engineering_profile
from .eval_report import EvalReport
from .layout_constraints import LayoutConstraints
from .layout_plan import LayoutPlan

SCHEMA_MODELS = {
    "board_context.schema.json": BoardContext,
    "layout_constraints.schema.json": LayoutConstraints,
    "layout_plan.schema.json": LayoutPlan,
    "eval_report.schema.json": EvalReport,
}


def export_json_schemas(output_dir: Path) -> list[Path]:
    """Export all four frozen JSON schemas to docs/schemas/."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for filename, model_cls in SCHEMA_MODELS.items():
        schema = model_cls.model_json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        target = output_dir / filename
        target.write_text(
            json.dumps(schema, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        written.append(target)
    return written


__all__ = [
    "BoardContext",
    "EngineeringProfile",
    "load_engineering_profile",
    "LayoutConstraints",
    "LayoutPlan",
    "EvalReport",
    "SCHEMA_MODELS",
    "export_json_schemas",
]
