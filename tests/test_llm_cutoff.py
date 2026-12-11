"""A reply cut off by max_tokens inside a tool call comes back from llama-server as a 500; the retry gets more room."""
from __future__ import annotations

import json

import httpx
import pytest

from atom.config import Settings
from atom.llm import LLM, LLMError, MAX_RETRY_TOKENS

PARSE_ERROR = {"error": {"code": 500, "type": "server_error",
                         "message": "Failed to parse tool call arguments as JSON: parse error at line 1"}}
OK_STREAM = ('data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\n'
             'data: {"usage":{"prompt_tokens":1,"completion_tokens":1}}\n\ndata: [DONE]\n\n')


def make_llm(monkeypatch, handler) -> LLM:
    llm = LLM(Settings())
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(LLM, "_make_client", staticmethod(
        lambda s, base_url=None: httpx.AsyncClient(base_url="http://llm/v1", transport=transport)))
    async def no_sleep(_):
        return None
    monkeypatch.setattr("atom.llm.asyncio.sleep", no_sleep)
    return llm


async def test_cut_off_tool_call_is_retried_with_more_tokens(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["max_tokens"])
        if len(seen) < 3:
            return httpx.Response(500, json=PARSE_ERROR)
        return httpx.Response(200, text=OK_STREAM, headers={"content-type": "text/event-stream"})

    res = await make_llm(monkeypatch, handler).chat([{"role": "user", "content": "x"}], max_tokens=600)
    assert seen == [600, 1200, 2400]
    assert res.content == "hi"


async def test_increase_is_capped(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["max_tokens"])
        return httpx.Response(500, json=PARSE_ERROR)

    with pytest.raises(LLMError):
        await make_llm(monkeypatch, handler).chat([{"role": "user", "content": "x"}], max_tokens=6000)
    assert seen == [6000, MAX_RETRY_TOKENS, MAX_RETRY_TOKENS]


async def test_other_server_errors_keep_the_same_max_tokens(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["max_tokens"])
        return httpx.Response(503, text="busy")

    with pytest.raises(LLMError):
        await make_llm(monkeypatch, handler).chat([{"role": "user", "content": "x"}], max_tokens=600)
    assert seen == [600, 600, 600]
