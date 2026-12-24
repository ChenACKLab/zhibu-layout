"""CLI entrypoint for Module 4: `python -m src.engine --project ... --context ... --plan ... --out-dir ...`."""

from __future__ import annotations

import argparse
from pathlib import Path

from rich.console import Console

from src.schemas import BoardContext, LayoutPlan

from .executor import LayoutEngineExecutor


def main() -> None:
    parser = argparse.ArgumentParser(description="Execute Module 4 deterministic legalizer, EDA writeback, and routing")
    parser.add_argument("--project", required=True, help="Source .eprj3 project path (read-only)")
    parser.add_argument("--context", required=True, help="Path to board_context.json")
    parser.add_argument("--plan", required=True, help="Path to layout_plan.json")
    parser.add_argument("--out-dir", required=True, help="Output directory for modified .eprj3 copy")
    parser.add_argument("--router", choices=["builtin", "freerouting", "none"], default="builtin")
    parser.add_argument("--route-timeout", type=int, default=120, help="Autorouting timeout seconds")
    parser.add_argument("--visible", action="store_true", help="Show EDA GUI window")
    args = parser.parse_args()

    console = Console()
    ctx = BoardContext.model_validate_json(Path(args.context).read_text(encoding="utf-8"))
    plan = LayoutPlan.model_validate_json(Path(args.plan).read_text(encoding="utf-8"))

    result = LayoutEngineExecutor().execute(
        project_path=args.project,
        context=ctx,
        plan=plan,
        output_project_dir=args.out_dir,
        router_preference=args.router,
        autoroute_timeout_sec=args.route_timeout,
        headless=not args.visible,
    )
    diag = result.legalized.diagnostics
    console.print(
        f"[green]Engine finished[/green] in {result.engine_latency_sec}s -> {result.output_eprj3_file}\n"
        f"  modified={result.modified_count} | overlaps={diag.overlap_count} | out_of_board={diag.out_of_board_count} | "
        f"hole_violations={diag.hole_violation_count}\n"
        f"  initial_ratlines={result.initial_ratlines} | router={result.router_backend} ({result.routing_state}) | "
        f"pours={result.pour_results} | saved={result.saved}"
    )
    if result.warnings:
        for w in result.warnings:
            console.print(f"  [yellow]WARN:[/yellow] {w}")


if __name__ == "__main__":
    main()
