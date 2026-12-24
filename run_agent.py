"""zhibu-layout main closed-loop CLI entrypoint.

Orchestrates:
  Module 1 (Parse) -> Module 2 (3-Tier Knowledge Funnel) ->
  [Iter 1..max_iters]: Module 3 (LLM Planner) -> Module 4 (Deterministic Legalizer + EDA Writeback + Route + Pour)
                       -> Module 5 (Fresh-Session Native DRC/Ratline Evaluation)
  -> Saves best `.eprj3`, Markdown report, and appends telemetry row to `benchmark_summary.csv`.
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from rich.console import Console
from rich.table import Table

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.bridge.lceda_cli import LcedaCli
from src.engine import LayoutEngineExecutor
from src.evaluator import FreshSessionEvaluator, render_eval_markdown
from src.knowledge import KnowledgeRetriever
from src.planner import LayoutPlanner, build_rule_based_baseline_plan
from src.schemas.engineering_profile import load_engineering_profile
from src.schemas.eval_report import EvalReport, ProviderName, RunTelemetry

BENCHMARK_CSV_HEADERS = [
    "run_id",
    "timestamp_utc",
    "project_name",
    "copper_layers",
    "planner_mode",
    "provider",
    "model",
    "iterations_run",
    "best_iter",
    "total_tokens",
    "llm_latency_sec",
    "engine_latency_sec",
    "total_latency_sec",
    "router_backend",
    "drc_errors",
    "unrouted_ratlines",
    "unrouted_rate",
    "total_trace_length_mm",
    "via_count",
    "diff_pair_max_skew_mm",
    "primary_side_smd_ratio",
    "avg_decoupling_distance_mm",
    "constraint_compliance_rate",
    "overall_pass",
]


def _append_benchmark_csv(csv_path: Path, row: dict[str, object]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    file_exists = csv_path.exists() and csv_path.stat().st_size > 0
    with open(csv_path, "a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=BENCHMARK_CSV_HEADERS)
        if not file_exists:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in BENCHMARK_CSV_HEADERS})


def _score_report_for_best_selection(report: EvalReport) -> tuple[int, int, int, float, int]:
    """Lower tuple is better: pass first, then fewer DRC, fewer unrouted, higher compliance, fewer vias."""
    m = report.metrics
    return (
        0 if report.pass_status.overall_pass else 1,
        m.drc_error_count,
        m.unrouted_ratlines,
        round(-m.constraint_compliance_rate, 4),
        m.via_count,
    )


def run_closed_loop(
    *,
    project_path: str | Path,
    model_preset: str | None = None,
    planner_mode: Literal["llm", "agent-plan", "rule-baseline"] = "llm",
    plan_file: str | Path | None = None,
    agent_provider: ProviderName = "google",
    agent_model_name: str = "gemini-agent-host",
    max_iters: int = 3,
    router_preference: Literal["builtin", "freerouting", "none"] = "builtin",
    route_timeout_sec: int = 90,
    plan_only: bool = False,
    profile_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    benchmark_csv: str | Path = REPO_ROOT / "runs" / "benchmark_summary.csv",
    headless: bool = True,
) -> dict[str, object]:
    console = Console()
    t_total_start = time.perf_counter()
    ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    proj_stem = Path(project_path).stem
    model_tag = (
        (model_preset or "default")
        if planner_mode == "llm"
        else (agent_model_name if planner_mode == "agent-plan" else "rule-baseline")
    )
    run_id = f"{proj_stem}_{model_tag}_{ts_tag}"

    run_root = Path(out_dir).resolve() if out_dir else (REPO_ROOT / "runs" / run_id).resolve()
    run_root.mkdir(parents=True, exist_ok=True)

    cli = LcedaCli()
    console.print(f"[bold cyan]zhibu-layout[/bold cyan] run_id=[bold]{run_id}[/bold] | CLI v{cli.get_version()} | mode={cli.mode_query()}")

    # ---------------- Module 1: Parse ----------------
    from src.parser import parse_eprj3_project

    console.print("[cyan][1/5][/cyan] Parsing `.eprj3` project into `board_context.json`...")
    context = parse_eprj3_project(project_path, cli=cli, headless=headless)
    ctx_path = run_root / "board_context.json"
    ctx_path.write_text(context.model_dump_json(indent=2) + "\n", encoding="utf-8")
    console.print(
        f"      Parsed '{context.project.name}': {context.stackup.copper_layer_count}L, "
        f"{context.board.bbox_mm.width:.1f}x{context.board.bbox_mm.height:.1f}mm, "
        f"{len(context.components)} comps, {len(context.nets)} nets, {len(context.board.mounting_holes)} holes."
    )

    # ---------------- Module 2: 3-Tier Knowledge Funnel ----------------
    console.print("[cyan][2/5][/cyan] Running 3-tier traceable knowledge funnel -> `layout_constraints.json`...")
    constraints = KnowledgeRetriever().retrieve(context)
    constraints_path = run_root / "layout_constraints.json"
    constraints_path.write_text(constraints.model_dump_json(indent=2) + "\n", encoding="utf-8")
    cs = constraints.summary
    console.print(
        f"      Constraints={cs.total_constraints} (L1={cs.by_source_level.L1_LOCAL}, "
        f"L2_DS={cs.by_source_level.L2_DATASHEET}, L2_OSHW={cs.by_source_level.L2_OSHW}, "
        f"L3_FALLBACK={cs.by_source_level.L3_FALLBACK}, human_review={cs.needs_human_review_count})."
    )

    profile = load_engineering_profile(profile_path)
    planner = LayoutPlanner.from_model_preset(model_preset) if planner_mode == "llm" else None
    engine = LayoutEngineExecutor(cli=cli, profile=profile)
    evaluator = FreshSessionEvaluator(cli=cli)

    prev_report: EvalReport | None = None
    best_report: EvalReport | None = None
    best_iter_dir: Path | None = None

    cum_prompt_tokens = 0
    cum_completion_tokens = 0
    cum_total_tokens = 0
    cum_llm_latency = 0.0
    cum_engine_latency = 0.0

    for it in range(1, max(1, max_iters) + 1):
        iter_dir = run_root / f"iter_{it}"
        iter_dir.mkdir(parents=True, exist_ok=True)

        # ---------------- Module 3: Plan ----------------
        console.print(f"\n[bold magenta]=== Iteration {it}/{max_iters} ===[/bold magenta]")
        console.print("[cyan][3/5][/cyan] Generating high-level `layout_plan.json` (zero coordinates)...")
        if planner_mode == "llm" and planner is not None:
            plan_out = planner.plan(context, constraints, iteration=it, previous_report=prev_report)
            plan = plan_out.plan
            provider: ProviderName = plan_out.provider if plan_out.provider in {"google", "deepseek", "kimi", "openai", "glm"} else "google"  # type: ignore[assignment]
            model_name = plan_out.model
            p_tok, c_tok, t_tok = plan_out.prompt_tokens, plan_out.completion_tokens, plan_out.total_tokens
            llm_lat = plan_out.llm_latency_sec
        elif planner_mode == "agent-plan":
            from src.planner import validate_plan_semantics
            from src.schemas import LayoutPlan

            if not plan_file:
                raise ValueError("--planner-mode agent-plan requires --plan-file <layout_plan.json>")
            t_p0 = time.perf_counter()
            plan = LayoutPlan.model_validate_json(Path(plan_file).read_text(encoding="utf-8"))
            sem_errs = validate_plan_semantics(plan, context, constraints)
            if sem_errs:
                raise ValueError(f"Agent plan failed strict semantic validation: {sem_errs}")
            provider = agent_provider
            model_name = agent_model_name
            p_tok = c_tok = t_tok = 0
            llm_lat = round(time.perf_counter() - t_p0, 3)
        else:
            t_p0 = time.perf_counter()
            plan = build_rule_based_baseline_plan(context, constraints, iteration=it, previous_report=prev_report)
            provider = "google"
            model_name = "rule-baseline"
            p_tok = c_tok = t_tok = 0
            llm_lat = round(time.perf_counter() - t_p0, 3)

        cum_prompt_tokens += p_tok
        cum_completion_tokens += c_tok
        cum_total_tokens += t_tok
        cum_llm_latency = round(cum_llm_latency + llm_lat, 3)

        plan_path = iter_dir / "layout_plan.json"
        plan_path.write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
        console.print(
            f"      Plan ready ({plan.assembly_policy.placement_mode}, {len(plan.zones)} zones, "
            f"{len(plan.edge_locks)} edge locks, {len(plan.decoupling_pairings)} decoupling pairings) | "
            f"tokens={t_tok}, llm={llm_lat}s"
        )

        if plan_only:
            console.print(
                f"[yellow]--plan-only active (Human-in-the-loop gate):[/yellow] "
                f"Inspect {plan_path} before executing EDA writeback."
            )
            return {
                "run_id": run_id,
                "run_root": str(run_root),
                "plan_path": str(plan_path),
                "plan_only": True,
            }

        # ---------------- Module 4: Deterministic Legalize + Writeback + Route + Pour ----------------
        console.print("[cyan][4/5][/cyan] Legalizing geometry, writing back `.eprj3`, autorouting & pouring GND...")
        out_proj_dir = iter_dir / "output_project"
        exec_res = engine.execute(
            project_path=project_path,
            context=context,
            plan=plan,
            output_project_dir=out_proj_dir,
            router_preference=router_preference,
            autoroute_timeout_sec=route_timeout_sec,
            headless=headless,
        )
        cum_engine_latency = round(cum_engine_latency + exec_res.engine_latency_sec, 3)
        diag = exec_res.legalized.diagnostics
        import json as _json
        if exec_res.v2_stats:
            (iter_dir / "v2_engineering_trace.json").write_text(
                _json.dumps(exec_res.v2_stats, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        console.print(
            f"      Applied {exec_res.modified_count} comps (overlaps={diag.overlap_count}, "
            f"out_of_board={diag.out_of_board_count}, holes={diag.hole_violation_count}) | "
            f"router={exec_res.router_backend} ({exec_res.routing_state}) in {exec_res.engine_latency_sec}s"
        )
        if exec_res.power_plans:
            for pp in exec_res.power_plans:
                console.print(
                    f"      [green]PowerCalc {pp.net_name}[/green]: {pp.expected_current_a:.2f}A -> "
                    f"W_ipc={pp.ipc_min_width_mm:.2f}mm, ladder={pp.widths_mil}mil, neck={pp.neck_mil}mil, "
                    f"carrier={pp.delivery_mode}, pad={pp.pad_connection_mode}"
                )
        vstats = exec_res.v2_stats.get("viaStats") or {}
        if vstats:
            console.print(
                f"      [green]V2 Vias & Keepouts[/green]: stage1_vias={vstats.get('stage1', {}).get('byRole', {})}, "
                f"stitch_vias={vstats.get('stitch', {}).get('placedCount', 0)}, "
                f"xtal_keepouts={exec_res.v2_stats.get('crystalKeepoutCount', 0)}, "
                f"pwr_pours={exec_res.v2_stats.get('localPowerPours', [])}"
            )
        for w in exec_res.warnings:
            console.print(f"      [yellow]Engine WARN:[/yellow] {w}")

        # ---------------- Module 5: Independent Fresh-Session Evaluation ----------------
        console.print("[cyan][5/5][/cyan] Reopening saved `.eprj3` in a fresh session for native DRC & ratline eval...")
        telemetry = RunTelemetry(
            provider=provider,
            model=model_name,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=t_tok,
            llm_latency_sec=llm_lat,
            engine_latency_sec=exec_res.engine_latency_sec,
            total_latency_sec=round(llm_lat + exec_res.engine_latency_sec, 3),
            router_backend=exec_res.router_backend,
        )
        report = evaluator.evaluate(
            eprj3_path=exec_res.output_eprj3_file,
            run_id=run_id,
            iteration=it,
            context=context,
            constraints=constraints,
            plan=plan,
            telemetry=telemetry,
            initial_ratlines=exec_res.initial_ratlines,
            screenshot_out_path=iter_dir / "preview.png",
            headless=headless,
        )

        rep_json_path = iter_dir / "eval_report.json"
        rep_md_path = iter_dir / "eval_report.md"
        rep_json_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        rep_md_path.write_text(render_eval_markdown(report), encoding="utf-8")

        m = report.metrics
        console.print(
            f"      [bold]Iter {it} Eval[/bold]: pass={report.pass_status.overall_pass} | "
            f"DRC={m.drc_error_count} ({report.verification_session.drc_state}) | "
            f"unrouted={m.unrouted_ratlines} ({m.unrouted_rate*100:.1f}%) | "
            f"len={m.total_trace_length_mm:.1f}mm | vias={m.via_count} | "
            f"compliance={m.constraint_compliance_rate*100:.1f}%"
        )

        if best_report is None or _score_report_for_best_selection(report) < _score_report_for_best_selection(best_report):
            best_report = report
            best_iter_dir = iter_dir

        prev_report = report
        if report.pass_status.overall_pass:
            console.print(f"[bold green]Target acceptance criteria achieved at iteration {it}! Stopping loop.[/bold green]")
            break

    # Copy best iteration artifacts to top-level run_root for effortless inspection
    assert best_report is not None and best_iter_dir is not None
    final_proj_dir = run_root / "best_output_project"
    if final_proj_dir.exists():
        shutil.rmtree(final_proj_dir)
    shutil.copytree(best_iter_dir / "output_project", final_proj_dir)
    shutil.copy2(best_iter_dir / "eval_report.json", run_root / "eval_report.json")
    shutil.copy2(best_iter_dir / "eval_report.md", run_root / "eval_report.md")
    if (best_iter_dir / "preview.png").exists():
        shutil.copy2(best_iter_dir / "preview.png", run_root / "preview.png")

    total_wall_sec = round(time.perf_counter() - t_total_start, 3)
    bm = best_report.metrics
    bt = best_report.run_telemetry

    csv_row: dict[str, object] = {
        "run_id": run_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "project_name": context.project.name,
        "copper_layers": bm.copper_layer_count,
        "planner_mode": planner_mode,
        "provider": bt.provider,
        "model": bt.model,
        "iterations_run": prev_report.iteration if prev_report else 1,
        "best_iter": best_report.iteration,
        "total_tokens": cum_total_tokens,
        "llm_latency_sec": cum_llm_latency,
        "engine_latency_sec": cum_engine_latency,
        "total_latency_sec": total_wall_sec,
        "router_backend": bt.router_backend,
        "drc_errors": bm.drc_error_count,
        "unrouted_ratlines": bm.unrouted_ratlines,
        "unrouted_rate": bm.unrouted_rate,
        "total_trace_length_mm": bm.total_trace_length_mm,
        "via_count": bm.via_count,
        "diff_pair_max_skew_mm": bm.diff_pair_max_skew_mm if bm.diff_pair_max_skew_mm is not None else "",
        "primary_side_smd_ratio": bm.side_distribution.primary_side_smd_ratio,
        "avg_decoupling_distance_mm": bm.avg_decoupling_distance_mm if bm.avg_decoupling_distance_mm is not None else "",
        "constraint_compliance_rate": bm.constraint_compliance_rate,
        "overall_pass": best_report.pass_status.overall_pass,
    }
    _append_benchmark_csv(Path(benchmark_csv), csv_row)

    summary_table = Table(title=f"zhibu-layout Final Summary ({run_id})")
    summary_table.add_column("Metric", style="cyan")
    summary_table.add_column("Value", style="bold")
    summary_table.add_row("Best Iteration", f"{best_report.iteration} / {prev_report.iteration if prev_report else 1}")
    summary_table.add_row("Overall Pass", "✅ PASS" if best_report.pass_status.overall_pass else "⚠️ PARTIAL")
    summary_table.add_row("DRC Errors", f"{bm.drc_error_count} ({best_report.verification_session.drc_state})")
    summary_table.add_row("Unrouted Ratlines", f"{bm.unrouted_ratlines} ({bm.unrouted_rate*100:.2f}%)")
    summary_table.add_row("Trace Length / Vias", f"{bm.total_trace_length_mm:.2f} mm / {bm.via_count} vias")
    summary_table.add_row("Constraint Compliance", f"{bm.constraint_compliance_rate*100:.1f}%")
    summary_table.add_row("Output .eprj3", str(final_proj_dir))
    summary_table.add_row("Benchmark CSV", str(Path(benchmark_csv).resolve()))
    console.print(summary_table)

    return csv_row


def main() -> None:
    parser = argparse.ArgumentParser(description="zhibu-layout closed-loop PCB layout & routing AI Agent")
    parser.add_argument("--project", required=True, help="Input .eprj3 file or project folder")
    parser.add_argument("--model", default=None, help="Model preset from config/models.yaml (e.g. gemini-flash, deepseek-chat, kimi-k2, openai-gpt4o, glm-4-plus)")
    parser.add_argument("--planner-mode", choices=["llm", "agent-plan", "rule-baseline"], default="llm")
    parser.add_argument("--plan-file", default=None, help="Path to externally authored layout_plan.json when --planner-mode agent-plan")
    parser.add_argument("--agent-provider", choices=["google", "deepseek", "kimi", "openai", "glm"], default="google")
    parser.add_argument("--agent-model", default="gemini-agent-host", help="Model label recorded in telemetry for --planner-mode agent-plan")
    parser.add_argument("--max-iters", type=int, default=3, help="Maximum closed-loop self-correction iterations (default: 3)")
    parser.add_argument("--router", choices=["builtin", "freerouting", "none"], default="builtin")
    parser.add_argument("--route-timeout", type=int, default=90, help="Autorouting timeout per iteration (sec)")
    parser.add_argument("--plan-only", action="store_true", help="Human-in-the-loop mode: stop after producing layout_plan.json")
    parser.add_argument("--profile", default=None, help="Path to user engineering_profile.yaml (copper oz, temp rise, pad connection, routing order)")
    parser.add_argument("--out-dir", default=None, help="Optional output run directory")
    parser.add_argument("--benchmark-csv", default=str(REPO_ROOT / "runs" / "benchmark_summary.csv"))
    parser.add_argument("--visible", action="store_true", help="Show EDA desktop window instead of headless mode")
    args = parser.parse_args()

    run_closed_loop(
        project_path=args.project,
        model_preset=args.model,
        planner_mode=args.planner_mode,
        plan_file=args.plan_file,
        agent_provider=args.agent_provider,
        agent_model_name=args.agent_model,
        max_iters=args.max_iters,
        router_preference=args.router,
        route_timeout_sec=args.route_timeout,
        plan_only=args.plan_only,
        profile_path=args.profile,
        out_dir=args.out_dir,
        benchmark_csv=args.benchmark_csv,
        headless=not args.visible,
    )


if __name__ == "__main__":
    main()
