"""Local LLM backend — OpenAI or Gemini, selected by LLM_PROVIDER.

``make_llm(provider, model)`` returns a callable the highlight ranker can use,
so a single run can override the configured model without touching the
environment. That matters in practice: weak models ignore the clip-duration
rules in the prompt and return a handful of 4-second slices.
"""
from typing import Callable, Optional

from ..config import (
    GEMINI_MODEL,
    LLM_PROVIDER,
    OPENAI_MODEL,
    require_gemini_key,
    require_openai_key,
)

# Models offered in the web UI. Not exhaustive — any model id the provider
# accepts still works when passed explicitly.
KNOWN_MODELS = {
    "openai": [
        {"id": "gpt-4o", "label": "GPT-4o — best clip selection", "recommended": True},
        {"id": "gpt-4o-mini", "label": "GPT-4o mini — cheapest, often returns very short clips"},
        {"id": "gpt-4.1", "label": "GPT-4.1"},
        {"id": "gpt-4.1-mini", "label": "GPT-4.1 mini"},
    ],
    "gemini": [
        {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash", "recommended": True},
        {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro — slower, stronger"},
    ],
}


def call_openai_llm(prompt: str, model: Optional[str] = None) -> str:
    """OpenAI Chat Completions backend used by --mode local."""
    try:
        from openai import OpenAI  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "openai is required for --mode local. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    client = OpenAI(api_key=require_openai_key())
    response = client.chat.completions.create(
        model=model or OPENAI_MODEL,
        temperature=0.7,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.choices[0].message.content or ""


def call_gemini_llm(prompt: str, model: Optional[str] = None) -> str:
    """Gemini backend used by --mode local when LLM_PROVIDER=gemini."""
    try:
        from google import genai  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "google-genai is required for LLM_PROVIDER=gemini. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    client = genai.Client(api_key=require_gemini_key())
    response = client.models.generate_content(
        model=model or GEMINI_MODEL,
        contents=prompt,
        config={
            "temperature": 0.2,
            "response_mime_type": "application/json",
            "max_output_tokens": 8192,
        },
    )
    return response.text or ""


def resolve_provider(provider: Optional[str] = None) -> str:
    resolved = (provider or LLM_PROVIDER or "openai").strip().lower()
    if resolved not in ("openai", "gemini"):
        raise RuntimeError(f"Unknown LLM provider {resolved!r}. Use 'openai' or 'gemini'.")
    return resolved


def active_model(provider: Optional[str] = None, model: Optional[str] = None) -> str:
    """The model id a run would actually use — for logs and the UI."""
    if model:
        return model
    return OPENAI_MODEL if resolve_provider(provider) == "openai" else GEMINI_MODEL


def make_llm(provider: Optional[str] = None, model: Optional[str] = None) -> Callable[[str], str]:
    """Build a prompt->text callable bound to a provider and model."""
    resolved = resolve_provider(provider)
    if resolved == "openai":
        return lambda prompt: call_openai_llm(prompt, model=model)
    return lambda prompt: call_gemini_llm(prompt, model=model)


def call_local_llm(prompt: str) -> str:
    """Dispatch to the configured local LLM provider (environment defaults)."""
    return make_llm()(prompt)
