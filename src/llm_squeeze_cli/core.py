from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from importlib import resources

import tiktoken
from jinja2 import Environment, StrictUndefined
from openai import OpenAI

from llm_squeeze_cli.config import (
    DEFAULT_DISABLE_THINKING,
    DEFAULT_MAX_INPUT_TOKENS,
    DEFAULT_MAX_RECOMPRESS_ATTEMPTS,
    DEFAULT_MODEL,
    build_missing_config_message,
)


class SqueezeError(RuntimeError):
    pass


@dataclass(slots=True)
class SqueezeRequest:
    text: str
    model: str = DEFAULT_MODEL
    max_input_tokens: int = DEFAULT_MAX_INPUT_TOKENS
    target_tokens: int | None = None
    max_recompress_attempts: int = DEFAULT_MAX_RECOMPRESS_ATTEMPTS
    disable_thinking: bool = DEFAULT_DISABLE_THINKING
    preserve_focus: str | None = None
    api_key: str | None = None
    base_url: str | None = None


@dataclass(slots=True)
class SqueezeResult:
    summary: str
    input_tokens: int
    output_tokens: int | None
    model: str
    target_tokens: int | None
    preserve_focus: str | None

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


@lru_cache(maxsize=None)
def _load_template(template_name: str):
    template_source = resources.files("llm_squeeze_cli.templates").joinpath(template_name).read_text(encoding="utf-8")
    environment = Environment(
        autoescape=False,
        lstrip_blocks=True,
        trim_blocks=True,
        undefined=StrictUndefined,
    )
    return environment.from_string(template_source)


def _render_template(template_name: str, **context: object) -> str:
    return _load_template(template_name).render(**context).strip()


def _encoding_for_model(model: str):
    try:
        return tiktoken.encoding_for_model(model)
    except KeyError:
        return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str, model: str) -> int:
    encoding = _encoding_for_model(model)
    return len(encoding.encode(text))


def _strip_reasoning_artifacts(text: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"^\s*(思考过程|推理过程)[:：].*$", "", cleaned, flags=re.MULTILINE)
    return cleaned.strip()


def _looks_like_minimax(model: str, base_url: str | None) -> bool:
    haystacks = [model.lower()]
    if base_url:
        haystacks.append(base_url.lower())
    return any("minimax" in item or "minimaxi" in item for item in haystacks)


def _looks_like_openai(base_url: str | None) -> bool:
    if not base_url:
        return True
    normalized = base_url.lower()
    return "api.openai.com" in normalized or "openai.azure.com" in normalized


def _temperature_for_request(request: SqueezeRequest) -> float:
    base_url = request.base_url or os.getenv("OPENAI_BASE_URL")
    if _looks_like_minimax(request.model, base_url):
        return 1.0
    return 0


def _build_provider_specific_kwargs(request: SqueezeRequest) -> dict[str, object]:
    if not request.disable_thinking:
        return {}
    base_url = request.base_url or os.getenv("OPENAI_BASE_URL")
    extra_body: dict[str, object] = {}

    if not _looks_like_openai(base_url):
        extra_body["reasoning"] = {"effort": "none"}
        extra_body["reasoning_effort"] = "none"

    if _looks_like_minimax(request.model, base_url):
        extra_body.update(
            {
                "reasoning_split": True,
                "thinking_budget": 0,
                "enable_thinking": False,
                "thinking": False,
            }
        )

    if not extra_body:
        return {}
    return {"extra_body": extra_body}


def _uses_reasoning_in_completion_budget(request: SqueezeRequest) -> bool:
    return _looks_like_minimax(request.model, request.base_url or os.getenv("OPENAI_BASE_URL"))


def _build_prompt(
    text: str,
    target_tokens: int | None,
    preserve_focus: str | None,
    *,
    retry_index: int = 0,
) -> str:
    return _render_template(
        "squeeze_prompt.j2",
        target_tokens=target_tokens,
        preserve_focus=preserve_focus,
        retry_index=retry_index,
        source_text=text,
    )


def _build_system_prompt() -> str:
    return _render_template("system_prompt.j2")


def _build_completion_token_budget(request: SqueezeRequest, target_tokens: int | None, *, expanded: bool = False) -> int | None:
    if not target_tokens:
        return None
    if _uses_reasoning_in_completion_budget(request):
        if expanded:
            return max(target_tokens + 2048, 4096)
        return target_tokens + 128
    return target_tokens


def _extract_summary_from_text(text: str) -> str:
    summary = _strip_reasoning_artifacts(text)
    if summary:
        fenced_json = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", summary, flags=re.DOTALL | re.IGNORECASE)
        if fenced_json:
            summary = fenced_json.group(1).strip()
        else:
            return summary

    if not summary:
        summary = text.strip()

    fenced_json = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", summary, flags=re.DOTALL | re.IGNORECASE)
    if fenced_json:
        summary = fenced_json.group(1).strip()

    if summary and not summary.startswith(("{", '"')):
        return summary

    try:
        payload = json.loads(summary)
    except json.JSONDecodeError:
        return ""

    if isinstance(payload, str):
        nested = payload.strip()
        if nested and nested != summary:
            return _extract_summary_from_text(nested)
        return nested

    if isinstance(payload, dict):
        raw_summary = payload.get("summary")
        if isinstance(raw_summary, str):
            cleaned_summary = _strip_reasoning_artifacts(raw_summary)
            if cleaned_summary.startswith("{") or cleaned_summary.startswith('"'):
                return _extract_summary_from_text(cleaned_summary)
            return cleaned_summary
    return ""


def _extract_summary_from_choice(choice: object) -> str:
    message = getattr(choice, "message", None)
    if message is None:
        return ""

    content = getattr(message, "content", None)
    if isinstance(content, str):
        summary = _extract_summary_from_text(content)
        if summary:
            return summary

    reasoning_details = getattr(message, "reasoning_details", None)
    if reasoning_details:
        pass

    return ""


def _looks_incomplete_summary(summary: str) -> bool:
    stripped = summary.strip()
    if not stripped:
        return True

    terminal_chars = "。！？!?；;…)]】』」》}\"'"
    if stripped[-1] in terminal_chars:
        return False

    if len(stripped) < 24:
        return True

    if re.search(r"[：:、，,]\s*$", stripped):
        return True

    if re.search(r"[一二三四五六七八九十]\s*$", stripped):
        return True

    return False


def _compress_once(
    client: OpenAI,
    *,
    request: SqueezeRequest,
    text: str,
    model: str,
    target_tokens: int | None,
    preserve_focus: str | None,
    retry_index: int,
) -> tuple[str, int | None]:
    prompt = _build_prompt(
        text,
        target_tokens,
        preserve_focus,
        retry_index=retry_index,
    )

    completion_kwargs = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": _build_system_prompt(),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": _temperature_for_request(request),
    }
    if request.disable_thinking:
        completion_kwargs["reasoning_effort"] = "none"
    token_budget = _build_completion_token_budget(request, target_tokens)
    if token_budget is not None:
        completion_kwargs["max_completion_tokens"] = token_budget
    completion_kwargs.update(_build_provider_specific_kwargs(request))

    response = client.chat.completions.create(**completion_kwargs)
    choice = response.choices[0]
    summary = _extract_summary_from_choice(choice)
    needs_fallback = _uses_reasoning_in_completion_budget(request) and (
        not summary or _looks_incomplete_summary(summary)
    )
    if needs_fallback:
        fallback_kwargs = dict(completion_kwargs)
        fallback_prompt = _build_prompt(
            text,
            target_tokens,
            preserve_focus,
            retry_index=retry_index,
        )
        fallback_kwargs["messages"] = [
            {
                "role": "system",
                "content": _build_system_prompt(),
            },
            {
                "role": "user",
                "content": fallback_prompt + "\n\n直接输出最终摘要正文，不要输出 JSON、代码块、解释或任何前置说明。",
            },
        ]
        fallback_kwargs["max_completion_tokens"] = _build_completion_token_budget(
            request,
            target_tokens,
            expanded=True,
        )
        fallback_response = client.chat.completions.create(**fallback_kwargs)
        fallback_choice = fallback_response.choices[0]
        summary = _extract_summary_from_choice(fallback_choice)
    if not summary:
        raise SqueezeError(
            "model returned no usable summary content after removing reasoning artifacts; "
            "try another model or a larger target token budget"
        )

    output_tokens = count_tokens(summary, model)
    return summary, output_tokens


def squeeze_text(request: SqueezeRequest) -> SqueezeResult:
    if not request.text.strip():
        raise SqueezeError("input text is empty")
    if request.target_tokens is not None and request.target_tokens <= 0:
        raise SqueezeError("target_tokens must be greater than 0")
    if request.max_recompress_attempts < 0:
        raise SqueezeError("max_recompress_attempts must be >= 0")

    input_tokens = count_tokens(request.text, request.model)
    if input_tokens > request.max_input_tokens:
        raise SqueezeError(
            f"input text is too large: {input_tokens} tokens > limit {request.max_input_tokens}"
        )

    api_key = request.api_key or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise SqueezeError(build_missing_config_message())

    client = OpenAI(api_key=api_key, base_url=request.base_url or os.getenv("OPENAI_BASE_URL"))
    current_text = request.text
    summary = ""
    output_tokens = None
    total_attempts = 1 + (request.max_recompress_attempts if request.target_tokens else 0)

    for attempt_index in range(total_attempts):
        summary, output_tokens = _compress_once(
            client,
            request=request,
            text=current_text,
            model=request.model,
            target_tokens=request.target_tokens,
            preserve_focus=request.preserve_focus,
            retry_index=attempt_index,
        )
        if request.target_tokens is None or output_tokens <= request.target_tokens:
            break

        if attempt_index == total_attempts - 1:
            raise SqueezeError(
                f"compressed output still exceeds target after {request.max_recompress_attempts} recompress attempts: "
                f"{output_tokens} tokens > target {request.target_tokens}"
            )
        current_text = summary

    return SqueezeResult(
        summary=summary,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        model=request.model,
        target_tokens=request.target_tokens,
        preserve_focus=request.preserve_focus,
    )