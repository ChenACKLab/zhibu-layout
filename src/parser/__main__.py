"""CLI entrypoint for Module 1: `python -m src.parser --project <path.eprj3> --out board_context.json`."""

from __future__ import annotations

import argparse
from pathlib import Path

from rich.console import Console

from .board_parser import parse_eprj3_project


def main() -> None:
    parser = argparse.ArgumentParser(description="Parse JLCEDA Pro .eprj3 into board_context.json")
    parser.add_argument("--project", required=True, help="Path to .eprj3 file or containing project folder")
    parser.add_argument("--board", default=None, help="Optional target board name")
    parser.add_argument("--out", required=True, help="Output JSON path (e.g., board_context.json)")
    parser.add_argument("--visible", action="store_true", help="Open visible EDA window instead of headless")
    args = parser.parse_args()

    console = Console()
    ctx = parse_eprj3_project(args.project, board_name=args.board, headless=not args.visible)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(ctx.model_dump_json(indent=2) + "\n", encoding="utf-8")
    console.print(
        f"[green]Parsed[/green] '{ctx.project.name}' ({ctx.stackup.copper_layer_count}L, "
        f"{ctx.board.bbox_mm.width:.1f}x{ctx.board.bbox_mm.height:.1f} mm, "
        f"{len(ctx.components)} comps, {len(ctx.nets)} nets, "
        f"{len(ctx.board.mounting_holes)} mounting holes) -> {out_path}"
    )


if __name__ == "__main__":
    main()
