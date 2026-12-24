"""CLI entrypoint for Module 3: `python -m src.planner --context ... --constraints ... --model ... --out layout_plan.json`."""

from __future__ import annotations

import argparse
from pathlib import Path

from rich.console import Console

from src.schemas import BoardContext, EvalReport, LayoutConstraints

from .layout_planner import LayoutPlanner, build_rule_based_baseline_plan


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Module 3 LLM Layout Planner")
    parser.add_argument("--context", required=True, help="Path to board_context.json")
    parser.add_argument("--constraints", required=True, help="Path to layout_constraints.json")
    parser.add_argument("--prev-report", default=None, help="Optional previous eval_report.json for iteration")
    parser.add_argument("--iteration", type=int, default=1, help="Iteration index (default: 1)")
    parser.add_argument("--model", default=None, help="Model preset from config/models.yaml (e.g. gemini-flash, deepseek-chat)")
    parser.add_argument(
        "--planner-mode",
        choices=["llm", "rule-baseline"],
        default="llm",
        help="Use LLM planner (default) or deterministic zero-LLM rule baseline for ablation",
    )
    parser.add_argument("--out", required=True, help="Output path for layout_plan.json")
    args = parser.parse_args()

    console = Console()
    ctx = BoardContext.model_validate_json(Path(args.context).read_text(encoding="utf-8"))
    constraints = LayoutConstraints.model_validate_json(Path(args.constraints).read_text(encoding="utf-8"))
    prev = (
        EvalReport.model_validate_json(Path(args.prev_report).read_text(encoding="utf-8"))
        if args.prev_report
        else None
    )

    if args.planner_mode == "rule-baseline":
        plan = build_rule_based_baseline_plan(ctx, constraints, iteration=args.iteration, previous_report=prev)
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
        console.print(
            f"[green]Rule-baseline plan[/green] ({plan.assembly_policy.placement_mode}, "
            f"{len(plan.zones)} zones, {len(plan.edge_locks)} edge locks, "
            f"{len(plan.decoupling_pairings)} decoupling pairings) -> {out_path}"
        )
        return

    planner = LayoutPlanner.from_model_preset(args.model)
    result = planner.plan(ctx, constraints, iteration=args.iteration, previous_report=prev)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(result.plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
    console.print(
        f"[green]LLM plan[/green] [{result.provider}/{result.model}] "
        f"tokens={result.total_tokens}, latency={result.llm_latency_sec}s, retries={result.retries_used} -> {out_path}"
    )


if __name__ == "__main__":
    main()
