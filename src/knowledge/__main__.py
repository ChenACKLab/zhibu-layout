"""CLI entrypoint for Module 2: `python -m src.knowledge --context board_context.json --out layout_constraints.json`."""

from __future__ import annotations

import argparse
from pathlib import Path

from rich.console import Console

from src.schemas import BoardContext

from .retriever import KnowledgeRetriever


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate traceable layout_constraints.json via 3-tier funnel")
    parser.add_argument("--context", required=True, help="Path to board_context.json")
    parser.add_argument("--out", required=True, help="Output path for layout_constraints.json")
    args = parser.parse_args()

    console = Console()
    ctx = BoardContext.model_validate_json(Path(args.context).read_text(encoding="utf-8"))
    constraints = KnowledgeRetriever().retrieve(ctx)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(constraints.model_dump_json(indent=2) + "\n", encoding="utf-8")

    s = constraints.summary
    console.print(
        f"[green]Retrieved[/green] {s.total_constraints} constraints -> {out_path} "
        f"(L1={s.by_source_level.L1_LOCAL}, L2_DS={s.by_source_level.L2_DATASHEET}, "
        f"L2_OSHW={s.by_source_level.L2_OSHW}, L3_FALLBACK={s.by_source_level.L3_FALLBACK}, "
        f"human_review={s.needs_human_review_count})"
    )


if __name__ == "__main__":
    main()
