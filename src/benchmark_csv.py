"""Benchmark telemetry CSV writer with safe legacy-header migration."""

from __future__ import annotations

import csv
from pathlib import Path

BENCHMARK_CSV_HEADERS = [
    "run_id",
    "timestamp_utc",
    "project_name",
    "copper_layers",
    "planner_mode",
    "client",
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


def append_benchmark_csv(csv_path: Path, row: dict[str, object]) -> None:
    """Append a benchmark row, transparently upgrading older CSV headers lacking newer columns."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    file_exists = csv_path.exists() and csv_path.stat().st_size > 0

    if file_exists:
        existing_headers: list[str] = []
        existing_rows: list[dict[str, str]] = []
        needs_upgrade = False
        with open(csv_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            existing_headers = list(reader.fieldnames or [])
            if existing_headers != BENCHMARK_CSV_HEADERS:
                needs_upgrade = True
                existing_rows = list(reader)
        if needs_upgrade:
            merged_headers = list(BENCHMARK_CSV_HEADERS)
            for extra_col in existing_headers:
                if extra_col and extra_col not in merged_headers:
                    merged_headers.append(extra_col)
            with open(csv_path, "w", encoding="utf-8", newline="") as wf:
                writer = csv.DictWriter(wf, fieldnames=merged_headers)
                writer.writeheader()
                for old_row in existing_rows:
                    writer.writerow({k: old_row.get(k, "") for k in merged_headers})
                writer.writerow({k: row.get(k, "") for k in merged_headers})
            return

    with open(csv_path, "a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=BENCHMARK_CSV_HEADERS)
        if not file_exists:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in BENCHMARK_CSV_HEADERS})
