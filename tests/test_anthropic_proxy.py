"""The Anthropic adapter: effort/thinking become chat_template_kwargs, everything else passes through."""
from __future__ import annotations

import json

import httpx
import pytest

from atom import anthropic_proxy as ap


def body(**kw):
    return {"model": "qwen4-35b-a3b-uncensored", "max_tokens": 100, "messages": [], **kw}


def test_effort_maps_per_model_family():
    assert ap.map_effort("qwen4-x", "medium") == "high" and ap.map_effort("qwen4-x", "max") == "xhigh"
    assert ap.map_effort("qwen3.8-27b", "medium") == "medium" and ap.map_effort("qwen3.8-27b", "high") == "xhigh"
    assert ap.map_effort("qwen4-x", "bogus") is None


def test_template_kwargs_from_the_cli_request_shape():
    kw = ap.template_kwargs(body(thinking={"type": "adaptive", "display": "omitted"}, output_config={"effort": "low"}))
    assert kw == {"enable_thinking": True, "reasoning_effort": "low"}
    assert ap.template_kwargs(body(thinking={"type": "disabled"}, output_config={"effort": "high"})) == {"enable_thinking": False}
    assert ap.template_kwargs(body()) == {}                                  # no opinion: server defaults stay
    assert ap.template_kwargs(body(output_config="nonsense")) == {}


def test_rewrite_only_touches_messages_and_keeps_client_kwargs():
    raw = json.dumps(body(output_config={"effort": "xhigh"}, chat_template_kwargs={"reasoning_effort": "low"})).encode()
    out = json.loads(ap.rewrite("v1/messages", raw))
    assert out["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "low"}   # client wins
    assert out["messages"] == [] and out["max_tokens"] == 100
    assert ap.rewrite("v1/messages/count_tokens", raw) == raw
    assert ap.rewrite("v1/messages", b"not json") == b"not json"


@pytest.fixture
def upstream(client, svc, monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"] = str(request.url), json.loads(request.content or b"{}")
        if request.url.path.endswith("/boom"):
            return httpx.Response(500, json={"error": "x"})
        return httpx.Response(200, stream=httpx.ByteStream(b'data: {"ok":1}\n\n'), headers={"content-type": "text/event-stream"})

    async def fake_open(root, method, path, raw, headers, client=None):
        c = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        req = c.build_request(method, f"{root}/{path}", content=ap.rewrite(path, raw) if method == "POST" else None)
        return c, await c.send(req, stream=True)

    monkeypatch.setattr(ap, "open_upstream", fake_open)
    monkeypatch.setattr(svc.llm, "_root", lambda profile=None: "http://llama.test", raising=False)
    return seen


def test_route_injects_kwargs_and_streams_back(client, upstream):
    r = client.post("/anthropic/v1/messages", json=body(thinking={"type": "adaptive"}, output_config={"effort": "high"}))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream") and '"ok":1' in r.text
    assert upstream["url"] == "http://llama.test/v1/messages"
    assert upstream["body"]["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "high"}


def test_route_refuses_other_paths(client, upstream):
    assert client.post("/anthropic/v1/chat/completions", json={}).status_code == 404
    assert client.get("/anthropic/props").status_code == 404


def test_output_config_effort_is_rewritten_to_a_level_the_template_accepts():
    """llama-server converts output_config.effort itself and rejects medium/max on Qwen4: send the mapped level."""
    for sent, want in (("medium", "high"), ("max", "xhigh"), ("low", "low")):
        out = json.loads(ap.rewrite("v1/messages", json.dumps(body(output_config={"effort": sent})).encode()))
        assert out["output_config"]["effort"] == want and out["chat_template_kwargs"]["reasoning_effort"] == want
    out = json.loads(ap.rewrite("v1/messages", json.dumps(body(output_config={"effort": "bogus"})).encode()))
    assert "effort" not in out["output_config"]


def test_adaptive_thinking_gets_a_token_budget(monkeypatch):
    """Claude Code sends adaptive thinking, which llama-server runs unbounded; the adapter bounds it by level."""
    monkeypatch.delenv("ATOM_THINKING_BUDGET", raising=False)
    for effort, want in (("low", 2048), ("medium", 8192), ("max", 16384)):
        out = json.loads(ap.rewrite("v1/messages", json.dumps(
            body(thinking={"type": "adaptive"}, output_config={"effort": effort})).encode()))
        assert out["thinking"] == {"type": "enabled", "budget_tokens": want}
    out = json.loads(ap.rewrite("v1/messages", json.dumps(body(thinking={"type": "enabled", "budget_tokens": 99})).encode()))
    assert out["thinking"]["budget_tokens"] == 99                               # the client's own budget stands
    out = json.loads(ap.rewrite("v1/messages", json.dumps(body(thinking={"type": "disabled"})).encode()))
    assert out["thinking"] == {"type": "disabled"}
    monkeypatch.setenv("ATOM_THINKING_BUDGET", "-1")
    out = json.loads(ap.rewrite("v1/messages", json.dumps(body(thinking={"type": "adaptive"})).encode()))
    assert out["thinking"] == {"type": "adaptive"}                              # unlimited: left alone
