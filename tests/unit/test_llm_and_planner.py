"""Unit tests for Module 3 (multi-LLM adapter, retry loop, semantic guardrails, ACC-04)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.knowledge import KnowledgeRetriever
from src.llm import RawLLMResult, StructuredLLMClient, extract_json_object, load_models_registry
from src.planner import LayoutPlanner, build_rule_based_baseline_plan, validate_plan_semantics
from src.schemas import BoardContext, LayoutPlan


class FakeRetryBackend:
    """Mock LLM backend that returns a sequence of responses to test validation retries."""

    def __init__(self, responses: list[str], provider: str = "deepseek", model: str = "deepseek-chat") -> None:
        self._responses = list(responses)
        self.provider = provider
        self.model = model
        self.preset_name = "deepseek-chat"
        self.prompts_seen: list[str] = []

    def complete(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True) -> RawLLMResult:
        self.prompts_seen.append(user_prompt)
        text = self._responses.pop(0)
        return RawLLMResult(
            text=text,
            prompt_tokens=500,
            completion_tokens=200,
            total_tokens=700,
            latency_sec=0.25,
        )


def _load_case1_context_or_sample() -> BoardContext:
    from tests.unit.test_knowledge_funnel import _make_sample_context

    return _make_sample_context(include_unknown_ic=True, copper_layers=2)


def test_extract_json_strips_think_tags_and_markdown_fences() -> None:
    raw = """<think>Let me analyze the USB layout...</think>
```json
{"hello": "world", "count": 2}
```
"""
    assert extract_json_object(raw) == {"hello": "world", "count": 2}


def test_models_registry_loads_all_five_providers() -> None:
    default_name, presets = load_models_registry()
    assert default_name in presets
    providers = {p.provider for p in presets.values()}
    assert providers == {"google", "deepseek", "kimi", "openai", "glm"}


def test_planner_rejects_coordinates_and_hallucinated_designator_then_retries_and_succeeds() -> None:
    ctx = _load_case1_context_or_sample()
    constraints = KnowledgeRetriever().retrieve(ctx)
    good_plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    # Attempt 1: illegal absolute coordinate x_mm inside zone
    bad_coord = good_plan.model_dump()
    bad_coord["zones"][0]["x_mm"] = 15.0

    # Attempt 2: hallucinated designator U404 inside edge_locks
    bad_des = good_plan.model_dump()
    bad_des["edge_locks"].append(
        {
            "designator": "U404",
            "edge": "NORTH",
            "order_along_edge": 1,
            "side": "TOP",
            "facing": "OUTWARD",
            "flush_to_edge": True,
        }
    )

    # Attempt 3: clean valid plan wrapped in <think> + markdown fence
    good_wrapped = f"<think>fixed</think>\n```json\n{good_plan.model_dump_json()}\n```"

    backend = FakeRetryBackend([json.dumps(bad_coord), json.dumps(bad_des), good_wrapped])
    planner = LayoutPlanner(StructuredLLMClient(backend, max_retries=3))
    out = planner.plan(ctx, constraints, iteration=1)

    assert out.retries_used == 2
    assert out.total_tokens == 2100  # 3 attempts x 700 tokens accumulated accurately
    assert out.provider == "deepseek"
    assert isinstance(out.plan, LayoutPlan)
    assert validate_plan_semantics(out.plan, ctx, constraints) == []
    # Verify retry feedback included exact hallucination error
    assert "U404" in backend.prompts_seen[2]


def test_semantic_validator_catches_invalid_inner_layer_on_2layer_board() -> None:
    ctx = _load_case1_context_or_sample()  # 2-layer board
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    plan.via_policy.ground_pour_layers.append("INNER_1")

    errs = validate_plan_semantics(plan, ctx, constraints)
    assert any("INNER_1" in e for e in errs)


def test_rule_baseline_plan_passes_semantics_on_real_case1_context() -> None:
    case1_ctx_path = Path(__file__).resolve().parents[2] / "runs" / "case1_board_context.json"
    if not case1_ctx_path.exists():
        pytest.skip("runs/case1_board_context.json not present in fresh checkout")
    ctx = BoardContext.model_validate_json(case1_ctx_path.read_text(encoding="utf-8"))
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    assert validate_plan_semantics(plan, ctx, constraints) == []
    assert len(plan.edge_locks) >= 2
    assert len(plan.decoupling_pairings) >= 4
