"""Єдина точка виклику Claude API для всього бота.

Моделі 5.6 (Opus/Sonnet) завжди «думають» перед відповіддю, і ці думки входять у max_tokens.
Тому для них: effort=low (менше думок — дешевше й швидше), запас +2048 токенів і повтор,
якщо відповідь обірвалась до тексту. Якщо нова модель недоступна — автоматичний відкат на попередню."""

import os
import sys

TOP = os.environ.get("TOP_MODEL", "claude-opus-5-6")        # найважливіші новини
SMART = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-6")  # огляди, аналіз, прогнози
FAST = os.environ.get("ALERT_MODEL", "claude-haiku-5-5")     # дрібні швидкі задачі
FALLBACK = {"claude-opus-5-6": "claude-sonnet-5-6", "claude-sonnet-5-6": "claude-sonnet-5-5"}
THINKING_EXTRA = 2048


def log(msg: str):
    print(msg, file=sys.stderr)


def _thinks(model: str) -> bool:
    return model.endswith("-5-6")


def ask(prompt: str, model: str = SMART, max_tokens: int = 1200, tools=None, effort: str = "low") -> tuple[str, str]:
    """(текст, stop_reason)."""
    import anthropic

    kw = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
    if tools:
        kw["tools"] = tools
    if _thinks(model):
        kw["max_tokens"] = max_tokens + THINKING_EXTRA
        kw["extra_body"] = {"output_config": {"effort": effort}}
    client = anthropic.Anthropic()
    try:
        msg = client.messages.create(**kw)
    except (anthropic.NotFoundError, anthropic.BadRequestError, anthropic.PermissionDeniedError) as e:
        if "credit balance" in str(e) or model not in FALLBACK:
            raise
        log(f"[ai] {model} недоступна ({str(e)[:120]}) — беру {FALLBACK[model]}")
        return ask(prompt, FALLBACK[model], max_tokens, tools, effort)
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
    if msg.stop_reason == "max_tokens" and _thinks(model) and len(text) < 40:
        log(f"[ai] {model}: думки забрали весь ліміт — повтор з більшим запасом")
        kw["max_tokens"] = kw["max_tokens"] * 2 + 4096
        msg = client.messages.create(**kw)
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
    return text, msg.stop_reason


def text(prompt: str, model: str = SMART, max_tokens: int = 1200, tools=None, effort: str = "low") -> str:
    return ask(prompt, model, max_tokens, tools, effort)[0]
