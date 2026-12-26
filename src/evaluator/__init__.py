"""Module 5: Independent fresh-session evaluator producing `EvalReport` JSON and Markdown."""

from .board_evaluator import FreshSessionEvaluator, build_eval_report_from_raw
from .html_report import render_eval_html
from .markdown_report import render_eval_markdown

__all__ = [
    "FreshSessionEvaluator",
    "build_eval_report_from_raw",
    "render_eval_html",
    "render_eval_markdown",
]
