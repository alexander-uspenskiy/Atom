"""Anthropic-API adapter for Claude Code (and other Anthropic clients) in front of llama-server.

llama-server speaks the Anthropic Messages API at `/v1/messages`, but it ignores the two fields a client uses to ask for
reasoning: `thinking` and `output_config.effort`. Its chat template is controlled by `chat_template_kwargs`
(`enable_thinking`, `reasoning_effort`), which Atom already sets on its own calls and which `/v1/messages` does honour
(checked against llama.cpp b12110+ master with Qwen4). This module translates the one into the other and relays
everything else untouched, so Katana's per-agent effort setting works on the local model.

Mounted by the server at `/anthropic/{path}`; point a client's ANTHROPIC_BASE_URL at `http://127.0.0.1:8787/anthropic`.
"""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

# Paths a client may use, relative to /anthropic. Everything else is refused: this is not a general proxy.
ALLOWED = {"v1/messages", "v1/messages/count_tokens", "v1/models"}

# Katana/Claude effort levels -> what each model family's chat template accepts.
#   Qwen4 template: xhigh | high | low (| off)      Qwen3.x template: low | medium | xhigh
EFFORT_QWEN4 = {"low": "low", "medium": "high", "high": "high", "xhigh": "xhigh", "max": "xhigh"}
EFFORT_DEFAULT = {"low": "low", "medium": "medium", "high": "xhigh", "xhigh": "xhigh", "max": "xhigh"}


# Thinking budget per mapped level, in tokens. Claude Code asks for "adaptive" thinking, which llama-server runs
# unbounded: a Qwen4 Developer stage reasoned for four 32k-token passes (55 minutes) without writing a line. A budget
# makes llama-server end the thinking itself. ATOM_THINKING_BUDGET overrides all levels (-1 = unlimited).
THINKING_BUDGET = {"low": 2048, "medium": 4096, "high": 8192, "xhigh": 16384}
DEFAULT_BUDGET = 8192


def thinking_budget(level: str | None) -> int:
    env = os.environ.get("ATOM_THINKING_BUDGET")
    if env and env.lstrip("-").isdigit():
        return int(env)
    return THINKING_BUDGET.get(level or "", DEFAULT_BUDGET)


def map_effort(model: str, effort: str) -> str | None:
    table = EFFORT_QWEN4 if (model or "").startswith("qwen4") else EFFORT_DEFAULT
    return table.get(effort)


def template_kwargs(body: dict[str, Any]) -> dict[str, Any]:
    """chat_template_kwargs for a Messages request, from its `thinking` and `output_config.effort`. Empty when the
    client asked for neither, so the server's own defaults stay in force."""
    out: dict[str, Any] = {}
    thinking = body.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type") == "disabled":
        return {"enable_thinking": False}
    if isinstance(thinking, dict) and thinking.get("type") in ("enabled", "adaptive"):
        out["enable_thinking"] = True
    effort = (body.get("output_config") or {}).get("effort") if isinstance(body.get("output_config"), dict) else None
    if isinstance(effort, str):
        mapped = map_effort(str(body.get("model") or ""), effort)
        if mapped:
            out["enable_thinking"] = True
            out["reasoning_effort"] = mapped
    return out


def rewrite(path: str, raw: bytes) -> bytes:
    """The request body to send upstream. Only POST /v1/messages is changed, and only by adding template kwargs the
    client did not set itself."""
    if path != "v1/messages":
        return raw
    try:
        body = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(body, dict):
        return raw
    extra = template_kwargs(body)
    cfg = body.get("output_config")
    has_effort = isinstance(cfg, dict) and "effort" in cfg
    if extra or has_effort:
        kwargs = body.get("chat_template_kwargs") if isinstance(body.get("chat_template_kwargs"), dict) else {}
        if extra:
            body["chat_template_kwargs"] = {**extra, **kwargs}
        thinking = body.get("thinking")
        if isinstance(thinking, dict) and thinking.get("type") in ("adaptive", "enabled") \
                and "budget_tokens" not in thinking:
            budget = thinking_budget((body.get("chat_template_kwargs") or {}).get("reasoning_effort"))
            if budget > 0:
                body["thinking"] = {"type": "enabled", "budget_tokens": budget}
        if has_effort:
            # llama-server also turns output_config.effort into reasoning_effort and 400s on levels the template lacks
            # (medium, max on Qwen4), so the client's value never goes upstream: the mapped one does, or none.
            mapped = (body.get("chat_template_kwargs") or {}).get("reasoning_effort")
            if mapped:
                cfg["effort"] = mapped
            else:
                cfg.pop("effort", None)
        return json.dumps(body).encode()
    return raw


async def open_upstream(root: str, method: str, path: str, raw: bytes, headers: dict[str, str],
                        client: httpx.AsyncClient | None = None) -> tuple[httpx.AsyncClient, httpx.Response]:
    """Sends the (rewritten) request and returns the client and the response, whose body is not read yet. The caller
    streams it and must close both, so a client that disconnects stops llama-server's generation."""
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(900, connect=5))
    fwd = {k: v for k, v in headers.items() if k.lower() in ("content-type", "accept", "anthropic-version")}
    req = client.build_request(method, f"{root}/{path}", content=rewrite(path, raw) if method == "POST" else None,
                               headers=fwd)
    try:
        return client, await client.send(req, stream=True)
    except BaseException:
        await client.aclose()
        raise
