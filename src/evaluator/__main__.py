"""CLI entrypoint for Module 5: `python -m src.evaluator --project <eprj3> --context ... --constraints ... --plan ... --out eval_report.json`."""

from __future__ import annotations

import argparse
from pathlib import Path

from rich.console import Console

from src.schemas import BoardContext, LayoutConstraints, LayoutPlan
from src.schemas.engineering_profile import load_engineering_profile
from src.schemas.eval_report import RunTelemetry

from .board_evaluator import FreshSessionEvaluator
from .markdown_report import render_eval_markdown


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Module 5 independent fresh-session PCB evaluation")
    parser.add_argument("--project", required=True, help="Saved .eprj3 project path to reopen in a fresh session")
    parser.add_argument("--context", required=True, help="Path to board_context.json")
    parser.add_argument("--constraints", required=True, help="Path to layout_constraints.json")
    parser.add_argument("--plan", required=True, help="Path to layout_plan.json")
    parser.add_argument("--out", required=True, help="Output eval_report.json path")
    parser.add_argument("--md-out", default=None, help="Optional Markdown report path")
    parser.add_argument("--screenshot-out", default=None, help="Optional PNG preview path")
    parser.add_argument("--profile", default=None, help="Optional engineering_profile.yaml path")
    parser.add_argument("--initial-ratlines", type=int, default=0)
    parser.add_argument("--run-id", default="eval-standalone")
    parser.add_argument("--iteration", type=int, default=1)
    args = parser.parse_args()

    console = Console()
    ctx = BoardContext.model_validate_json(Path(args.context).read_text(encoding="utf-8-sig"))
    constraints = LayoutConstraints.model_validate_json(Path(args.constraints).read_text(encoding="utf-8-sig"))
    plan = LayoutPlan.model_validate_json(Path(args.plan).read_text(encoding="utf-8-sig"))
    profile = load_engineering_profile(args.profile)

    telemetry = RunTelemetry(
        provider="google",
        model="standalone-eval",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        llm_latency_sec=0.0,
        engine_latency_sec=0.0,
        total_latency_sec=0.0,
        router_backend="lceda_builtin",
    )

    report = FreshSessionEvaluator().evaluate(
        eprj3_path=args.project,
        run_id=args.run_id,
        iteration=args.iteration,
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=telemetry,
        initial_ratlines=args.initial_ratlines,
        screenshot_out_path=args.screenshot_out,
        profile=profile,
    )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")

    md_path = Path(args.md_out) if args.md_out else out_path.with_suffix(".md")
    md_path.write_text(render_eval_markdown(report), encoding="utf-8")

    m = report.metrics
    console.print(
        f"[green]Fresh-session eval done[/green] (session={report.verification_session.session_id}) -> {out_path}\n"
        f"  overall_pass={report.pass_status.overall_pass} | DRC={m.drc_error_count} ({report.verification_session.drc_state}) | "
        f"unrouted={m.unrouted_ratlines} ({m.unrouted_rate*100:.1f}%) | length={m.total_trace_length_mm:.2f}mm | "
        f"vias={m.via_count} | compliance={m.constraint_compliance_rate*100:.1f}%"
    )


if __name__ == "__main__":
    main()
