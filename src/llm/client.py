"""Unified multi-vendor LLM client supporting Google, DeepSeek, Kimi, OpenAI, and GLM.

Features:
- Config-driven one-switch model selection (`config/models.yaml`)
- Strict Pydantic JSON Schema validation + domain semantic validation with automated error-feedback retries
- Full telemetry logging (provider, model, prompt/completion/total tokens, latency, retries)
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, TypeVar

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from src.paths import get_models_config_path, get_zhibu_home

REPO_ROOT = get_zhibu_home()
DEFAULT_MODELS_CONFIG = get_models_config_path()

TModel = TypeVar("TModel", bound=BaseModel)


class LLMCallError(RuntimeError):
    """Raised when an LLM call fails or exhausts retries without valid structured output."""


@dataclass(frozen=True)
class ModelPreset:
    preset_name: str
    provider: str
    vendor_display: str
    protocol: str
    model: str
    api_key_env: str
    base_url_env: str | None
    default_base_url: str | None
    supports_structured_output: bool
    temperature: float
    max_tokens: int
    timeout_sec: int
    max_retries: int


@dataclass
class RawLLMResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_sec: float


@dataclass
class StructuredLLMResult:
    parsed: Any
    provider: str
    model: str
    preset_name: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_sec: float
    retries_used: int
    raw_text: str


class RawCompletionBackend(Protocol):
    provider: str
    model: str
    preset_name: str

    def complete(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True) -> RawLLMResult:
        ...


def load_models_registry(config_path: Path | None = None) -> tuple[str, dict[str, ModelPreset]]:
    """Load `config/models.yaml` and return `(default_preset_name, presets_by_name)`."""
    resolved_cfg = config_path if config_path is not None else get_models_config_path()
    load_dotenv(get_zhibu_home() / ".env", override=False)
    data = yaml.safe_load(resolved_cfg.read_text(encoding="utf-8"))
    defaults = data.get("defaults") or {}
    presets: dict[str, ModelPreset] = {}
    for name, entry in (data.get("models") or {}).items():
        presets[name] = ModelPreset(
            preset_name=name,
            provider=str(entry["provider"]),
            vendor_display=str(entry.get("vendor_display", entry["provider"])),
            protocol=str(entry["protocol"]),
            model=str(entry["model"]),
            api_key_env=str(entry["api_key_env"]),
            base_url_env=entry.get("base_url_env"),
            default_base_url=entry.get("default_base_url"),
            supports_structured_output=bool(entry.get("supports_structured_output", True)),
            temperature=float(entry.get("temperature", defaults.get("temperature", 0.1))),
            max_tokens=int(entry.get("max_tokens", defaults.get("max_tokens", 8192))),
            timeout_sec=int(entry.get("timeout_sec", defaults.get("timeout_sec", 120))),
            max_retries=int(entry.get("max_retries", defaults.get("max_retries", 3))),
        )
    return str(data["default_model"]), presets


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Robustly extract a JSON object from LLM text (strips `<think>` tags and ```json fences)."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()

    # Try fenced ```json ... ``` block first
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()

    # Direct parse attempt
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # Fallback: locate outermost balanced `{ ... }`
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        obj = json.loads(cleaned[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise json.JSONDecodeError("No JSON object found in LLM output.", cleaned, 0)


class GoogleGenAIBackend:
    """Adapter for Google Gemini via official `google-genai` SDK."""

    def __init__(self, preset: ModelPreset, api_key: str) -> None:
        from google import genai

        self.preset = preset
        self.provider = preset.provider
        self.model = preset.model
        self.preset_name = preset.preset_name
        self._client = genai.Client(api_key=api_key)

    def complete(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True) -> RawLLMResult:
        from google.genai import types

        t0 = time.perf_counter()
        cfg_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": self.preset.temperature,
            "max_output_tokens": self.preset.max_tokens,
        }
        if json_mode and self.preset.supports_structured_output:
            cfg_kwargs["response_mime_type"] = "application/json"

        resp = self._client.models.generate_content(
            model=self.preset.model,
            contents=user_prompt,
            config=types.GenerateContentConfig(**cfg_kwargs),
        )
        latency = round(time.perf_counter() - t0, 3)
        text = getattr(resp, "text", None) or ""
        usage = getattr(resp, "usage_metadata", None)
        p_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
        c_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
        t_tok = int(getattr(usage, "total_token_count", p_tok + c_tok) or (p_tok + c_tok))
        return RawLLMResult(
            text=text,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=t_tok,
            latency_sec=latency,
        )


class OpenAICompatibleBackend:
    """Unified adapter for DeepSeek, Kimi (Moonshot), OpenAI, and GLM (Zhipu)."""

    def __init__(self, preset: ModelPreset, api_key: str, base_url: str | None) -> None:
        from openai import OpenAI

        self.preset = preset
        self.provider = preset.provider
        self.model = preset.model
        self.preset_name = preset.preset_name
        self._client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=float(preset.timeout_sec),
        )

    def complete(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True) -> RawLLMResult:
        t0 = time.perf_counter()
        kwargs: dict[str, Any] = {
            "model": self.preset.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.preset.temperature,
            "max_tokens": self.preset.max_tokens,
        }
        if json_mode and self.preset.supports_structured_output:
            kwargs["response_format"] = {"type": "json_object"}

        try:
            resp = self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            # Some reasoning models reject response_format or temperature; retry once cleanly without them
            if "response_format" in kwargs or "temperature" in kwargs:
                kwargs.pop("response_format", None)
                if "temperature" in str(exc).lower():
                    kwargs.pop("temperature", None)
                resp = self._client.chat.completions.create(**kwargs)
            else:
                raise

        latency = round(time.perf_counter() - t0, 3)
        choice = resp.choices[0] if resp.choices else None
        text = (choice.message.content or "") if choice and choice.message else ""
        usage = getattr(resp, "usage", None)
        p_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        c_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        t_tok = int(getattr(usage, "total_tokens", p_tok + c_tok) or (p_tok + c_tok))
        return RawLLMResult(
            text=text,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            total_tokens=t_tok,
            latency_sec=latency,
        )


def create_backend(
    preset_name: str | None = None,
    *,
    config_path: Path = DEFAULT_MODELS_CONFIG,
) -> tuple[ModelPreset, RawCompletionBackend]:
    default_name, presets = load_models_registry(config_path)
    chosen = preset_name or default_name
    if chosen not in presets:
        raise LLMCallError(f"Unknown model preset '{chosen}'. Available: {', '.join(sorted(presets))}")
    preset = presets[chosen]

    api_key = os.environ.get(preset.api_key_env, "").strip()
    if not api_key or api_key.startswith("your_"):
        raise LLMCallError(
            f"Missing API key for '{chosen}' ({preset.vendor_display}). "
            f"Please set environment variable {preset.api_key_env} in .env."
        )

    if preset.protocol == "google-genai":
        return preset, GoogleGenAIBackend(preset, api_key)
    if preset.protocol == "openai-compatible":
        base_url = (
            os.environ.get(preset.base_url_env, "").strip() if preset.base_url_env else ""
        ) or preset.default_base_url
        return preset, OpenAICompatibleBackend(preset, api_key, base_url)
    raise LLMCallError(f"Unsupported LLM protocol '{preset.protocol}' for preset '{chosen}'.")


class StructuredLLMClient:
    """Executes schema-enforced structured JSON generation with semantic-check feedback retries."""

    def __init__(self, backend: RawCompletionBackend, *, max_retries: int = 3) -> None:
        self.backend = backend
        self.max_retries = max(1, max_retries)

    @classmethod
    def from_preset(
        cls,
        preset_name: str | None = None,
        *,
        config_path: Path = DEFAULT_MODELS_CONFIG,
    ) -> "StructuredLLMClient":
        preset, backend = create_backend(preset_name, config_path=config_path)
        return cls(backend, max_retries=preset.max_retries)

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
        semantic_validator: Callable[[TModel], list[str]] | None = None,
    ) -> StructuredLLMResult:
        prompt = user_prompt
        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_tokens = 0
        total_latency = 0.0
        last_errors: list[str] = []
        last_raw = ""

        for attempt in range(1, self.max_retries + 1):
            raw = self.backend.complete(system_prompt, prompt, json_mode=True)
            total_prompt_tokens += raw.prompt_tokens
            total_completion_tokens += raw.completion_tokens
            total_tokens += raw.total_tokens
            total_latency = round(total_latency + raw.latency_sec, 3)
            last_raw = raw.text

            try:
                data = extract_json_object(raw.text)
                parsed = response_model.model_validate(data)
            except (json.JSONDecodeError, ValidationError) as exc:
                last_errors = [f"JSON/Schema validation failed: {exc}"]
                prompt = (
                    f"{user_prompt}\n\n"
                    f"### 上一次输出校验失败（第 {attempt} 次尝试），请严格修复以下错误后重新输出合法 JSON：\n"
                    + "\n".join(f"- {e}" for e in last_errors)
                )
                continue

            if semantic_validator is not None:
                sem_errors = semantic_validator(parsed)
                if sem_errors:
                    last_errors = sem_errors
                    prompt = (
                        f"{user_prompt}\n\n"
                        f"### 上一次输出存在工程语义违规（第 {attempt} 次尝试），请逐项修正后重新输出合法 JSON：\n"
                        + "\n".join(f"- {e}" for e in sem_errors)
                    )
                    continue

            return StructuredLLMResult(
                parsed=parsed,
                provider=self.backend.provider,
                model=self.backend.model,
                preset_name=self.backend.preset_name,
                prompt_tokens=total_prompt_tokens,
                completion_tokens=total_completion_tokens,
                total_tokens=total_tokens,
                latency_sec=total_latency,
                retries_used=attempt - 1,
                raw_text=raw.text,
            )

        raise LLMCallError(
            f"Model '{self.backend.preset_name}' failed validation after {self.max_retries} attempts. "
            f"Last errors: {last_errors}"
        )
