"""API tests with a scripted fake LLM (no model needed; the browser runs against the local fixture site)."""
from __future__ import annotations

import time

from tests.conftest import make_local_agent, read_sse, wait_run

DONE = lambda r="ok": {"calls": [("done", {"evidence": "e", "result": r, "success": True})]}  # noqa: E731


# ---------------------------------------------------------------- settings / agents
def test_settings_roundtrip_and_validation(client):
    s = client.get("/api/settings").json()
    assert {"values", "defaults", "schema"} <= set(s)
    assert any(x["key"] == "agent_thinking" and x["type"] == "select" for x in s["schema"])
    r = client.put("/api/settings", json={"values": {"temperature": 0.9, "agent_thinking": "off"}})
    assert r.status_code == 200 and r.json()["values"]["temperature"] == 0.9
    assert client.put("/api/settings", json={"values": {"agent_thinking": "sometimes"}}).status_code == 422
    assert client.put("/api/settings", json={"values": {"nope": 1}}).status_code == 422
    assert client.put("/api/settings", json={"values": {"temperature": 9}}).status_code == 422
    assert client.get("/api/settings").json()["values"]["agent_thinking"] == "off"


def test_agents_crud_and_default_protection(client):
    agents = client.get("/api/agents").json()
    default = next(a for a in agents if a["is_default"])
    assert client.delete(f"/api/agents/{default['id']}").status_code == 409
    a = make_local_agent(client, name="Watcher", allowed_domains=["Example.com"], thinking="off", tools=["open_url"])
    assert a["allowed_domains"] == ["example.com"] and "done" in a["tools"]          # done always allowed
    assert client.post("/api/agents", json={"name": "watcher"}).status_code == 409   # case-insensitive unique
    assert client.post("/api/agents", json={"name": "x", "tools": ["rm_rf"]}).status_code == 422
    assert client.put(f"/api/agents/{a['id']}", json={"effort": "xhigh"}).json()["effort"] == "xhigh"
    assert client.delete(f"/api/agents/{a['id']}").status_code == 204
    assert {t["name"] for t in client.get("/api/tools").json()} >= {"click", "done", "use_skill", "remember"}


# ---------------------------------------------------------------- runs
def test_run_end_to_end_events_tokens_and_screenshots(client, fake, site):
    agent = make_local_agent(client)
    fake.push({"content": "Reading the page.", "reasoning": "hmm", "calls": [("read_text", {})], "prompt": 1200,
               "cached": 0, "out": 30},
              {"content": "Done.", "calls": [("done", {"evidence": "saw it", "result": "Fixture Home", "success": True})],
               "prompt": 1500, "cached": 1200, "out": 25})
    r = client.post(f"/api/agents/{agent['id']}/run", json={"task": "Say the heading", "start_url": site.base + "/"})
    assert r.status_code == 202
    run_id = r.json()["run_id"]
    run = wait_run(client, run_id)
    assert run["status"] == "done" and run["success"] is True and run["result"] == "Fixture Home"
    assert run["steps"] == 2 and run["prompt_tokens"] == 2700 and run["cached_tokens"] == 1200
    assert run["processed_tokens"] == 1500 and run["completion_tokens"] == 55 and run["wall_seconds"] > 0

    detail = client.get(f"/api/runs/{run_id}").json()
    kinds = [(s["kind"], s["name"]) for s in detail["steps"]]
    assert ("tool", "read_text") in kinds and ("tool", "done") in kinds
    llm_step = next(s for s in detail["steps"] if s["kind"] == "llm")
    assert llm_step["prompt_tokens"] == 1200 and llm_step["decode_tps"] == 10.0 and llm_step["prefill_ms"] == 500

    events = read_sse(client, "GET", f"/api/runs/{run_id}/events")          # replay of a finished run
    types = [e["type"] for e in events]
    for needed in ("run_status", "step_start", "llm_end", "tool_start", "tool_end", "screenshot", "run_finished"):
        assert needed in types, f"missing {needed} in {types}"
    assert "token" not in types                                              # live-only
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    assert events[-1]["type"] == "run_finished" and events[-1]["success"] is True

    shot = client.get(f"/api/runs/{run_id}/shots/1.jpg")
    assert shot.status_code == 200 and shot.headers["content-type"] == "image/jpeg" and len(shot.content) > 500
    assert client.get(f"/api/runs/{run_id}/shots/999.jpg").status_code == 404
    assert client.get(f"/api/runs/{run_id}/trace.zip").status_code == 200

    listing = client.get("/api/runs?status=done").json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == run_id
    stats = client.get("/api/stats/summary?days=1").json()
    assert stats["runs"]["done"] == 1 and stats["tokens"]["input"] == 2700 and stats["tokens"]["output"] == 55
    assert stats["timing"]["avg_decode_tps"] == 10.0 and stats["by_agent"][0]["runs"] == 1
    assert stats["by_day"] and stats["slowest_runs"]


def test_live_stream_and_stop(client, fake, site):
    agent = make_local_agent(client)
    fake.push({"content": "thinking slowly", "calls": [("read_text", {})], "delay": 30})
    run_id = client.post(f"/api/agents/{agent['id']}/run", json={"task": "slow", "start_url": site.base + "/"}).json()["run_id"]
    deadline = time.time() + 20
    while client.get(f"/api/runs/{run_id}").json()["run"]["status"] != "running" and time.time() < deadline:
        time.sleep(0.1)
    time.sleep(0.5)
    stopped = client.post(f"/api/runs/{run_id}/stop")
    assert stopped.status_code == 200 and stopped.json()["status"] == "stopped"
    assert client.post(f"/api/runs/{run_id}/stop").status_code == 409
    events = read_sse(client, "GET", f"/api/runs/{run_id}/events")
    assert events[-1]["type"] == "run_finished" and events[-1]["status"] == "stopped"


def test_thinking_modes_and_slots(client, fake, site):
    off = make_local_agent(client, name="off-agent", thinking="off")
    fake.push({"calls": [("click", {"ref": "e999"})]}, {"calls": [("click", {"ref": "e999"})]},
              {"calls": [("click", {"ref": "e999"})]}, {"calls": [("click", {"ref": "e999"})]}, DONE())
    rid = client.post(f"/api/agents/{off['id']}/run", json={"task": "x", "start_url": site.base + "/"}).json()["run_id"]
    wait_run(client, rid)
    assert not any(c["think"] for c in fake.calls), "thinking=off must never think, even after repeated errors"

    fake.calls.clear()
    on = make_local_agent(client, name="on-agent", thinking="on", effort="medium")
    fake.push({"calls": [("read_text", {})]}, DONE())
    rid = client.post(f"/api/agents/{on['id']}/run", json={"task": "x", "start_url": site.base + "/"}).json()["run_id"]
    wait_run(client, rid)
    assert all(c["think"] and c["effort"] == "medium" and c["slot"] == 0 for c in fake.calls)

    fake.calls.clear()
    auto = make_local_agent(client, name="auto-agent", thinking="auto")
    bad = {"calls": [("click", {"ref": "e999"})]}
    fake.push(bad, bad, bad, DONE())            # 3 consecutive errors -> next call escalates on the spare slot
    rid = client.post(f"/api/agents/{auto['id']}/run",
                      json={"task": "x", "start_url": site.base + "/", "overrides": {"effort": "low"}}).json()["run_id"]
    wait_run(client, rid)
    assert [c["think"] for c in fake.calls] == [False, False, False, True]
    assert fake.calls[3]["slot"] == 1 and fake.calls[0]["slot"] == 0


def test_memory_injection_search_and_agent_tools(client, fake, site):
    m1 = client.post("/api/memories", json={"content": "The staff directory lists salaries in USD.", "tags": ["staff"]}).json()
    client.post("/api/memories", json={"content": "Always answer in French.", "pinned": True})
    client.post("/api/memories", json={"content": "Unrelated gardening tip about tomatoes"})
    assert [m["id"] for m in client.get("/api/memories?q=salaries").json()] == [m1["id"]]
    assert len(client.get("/api/memories?pinned=true").json()) == 1
    agent = make_local_agent(client, memory_scope="global")
    fake.push({"calls": [("remember", {"text": "Staff page is at /staff", "tags": ["site"]})]}, DONE())
    rid = client.post(f"/api/agents/{agent['id']}/run",
                      json={"task": "Check staff salaries", "start_url": site.base + "/staff"}).json()["run_id"]
    wait_run(client, rid)
    first_user = fake.calls[0]["messages"][1]["content"]
    assert "Always answer in French" in first_user and "salaries in USD" in first_user and "tomatoes" not in first_user
    pend = client.get("/api/actions?status=pending").json()
    assert len(pend) == 1 and pend[0]["kind"] == "save_memory" and pend[0]["created_by"] == "agent"
    ok = client.post(f"/api/actions/{pend[0]['id']}/approve").json()
    assert ok["status"] == "approved"
    assert any("Staff page is at /staff" in m["content"] for m in client.get("/api/memories?scope=global").json())
    none = make_local_agent(client, name="amnesiac", memory_scope="none")
    fake.calls.clear()
    fake.push(DONE())
    rid = client.post(f"/api/agents/{none['id']}/run", json={"task": "x", "start_url": site.base + "/"}).json()["run_id"]
    wait_run(client, rid)
    assert "remember" not in fake.calls[0]["tools"] and "Always answer in French" not in fake.calls[0]["messages"][1]["content"]


def test_update_memory_replaces_own_memory_and_remember_dedupes(client, fake, site):
    agent = make_local_agent(client, memory_scope="agent")
    scope = f"agent:{agent['id']}"
    mine = client.post("/api/memories", json={"content": "last status: 3 unread", "scope": scope}).json()
    other = client.post("/api/memories", json={"content": "global fact"}).json()
    fake.push({"calls": [("update_memory", {"id": mine["id"], "text": "last status: 0 unread", "title": "Status"}),
                         ("update_memory", {"id": other["id"], "text": "hijack"}),
                         ("remember", {"text": "last status: 3 unread"})]}, DONE())
    rid = client.post(f"/api/agents/{agent['id']}/run", json={"task": "status", "start_url": site.base + "/"}).json()["run_id"]
    wait_run(client, rid)
    assert f"[{mine['id']}]" in fake.calls[0]["messages"][1]["content"]
    pend = client.get("/api/actions?status=pending").json()
    assert [p["kind"] for p in pend] == ["update_memory"]          # foreign-scope update refused, duplicate remember skipped
    assert client.post(f"/api/actions/{pend[0]['id']}/approve").json()["status"] == "approved"
    got = client.get(f"/api/memories?scope={scope}").json()
    assert len(got) == 1 and got[0]["content"] == "last status: 0 unread" and got[0]["title"] == "Status"
    assert client.get("/api/memories?scope=global").json()[0]["content"] == "global fact"


def test_agent_state_roundtrip_and_injection(client, fake, site):
    agent = make_local_agent(client, tools=["read_text"])      # state works even with a restricted tool list
    url = f"/api/agents/{agent['id']}/state"
    assert client.get(url).json()["text"] == ""
    fake.push({"calls": [("set_state", {"text": "last seen: msg 42"})]}, DONE())
    rid = client.post(f"/api/agents/{agent['id']}/run", json={"task": "x", "start_url": site.base + "/"}).json()["run_id"]
    wait_run(client, rid)
    st = client.get(url).json()
    assert st["text"] == "last seen: msg 42" and st["updated_at"]
    fake.calls.clear()
    fake.push(DONE())
    rid = client.post(f"/api/agents/{agent['id']}/run", json={"task": "y", "start_url": site.base + "/"}).json()["run_id"]
    wait_run(client, rid)
    assert "last seen: msg 42" in fake.calls[0]["messages"][1]["content"]
    assert client.put(url, json={"text": "x" * 2001}).status_code == 422
    assert client.put(url, json={"text": "edited"}).json()["text"] == "edited"
    assert client.delete(url).json()["text"] == ""
    assert client.get("/api/agents/nope/state").status_code == 404


def test_skills_crud_and_use_skill(client, fake, site):
    sk = client.post("/api/skills", json={"name": "read-staff", "description": "How to read the staff table",
                                          "when_to_use": "staff questions", "body": "# Steps\n1. Open /staff\n2. read_text"})
    assert sk.status_code == 201
    assert client.post("/api/skills", json={"name": "Bad Name!", "description": "x", "body": "y"}).status_code == 422
    assert client.post("/api/skills", json={"name": "read-staff", "description": "x", "body": "y"}).status_code == 409
    assert client.put("/api/skills/read-staff", json={"enabled": True, "body": "# Steps\n1. changed"}).json()["body"].endswith("changed")
    agent = make_local_agent(client, skills=["read-staff"], instructions="Be brief.")
    fake.push({"calls": [("use_skill", {"name": "read-staff"})]}, DONE())
    rid = client.post(f"/api/agents/{agent['id']}/run", json={"task": "x", "start_url": site.base + "/"}).json()["run_id"]
    run = wait_run(client, rid)
    system = fake.calls[0]["messages"][0]["content"]
    assert "read-staff: How to read the staff table" in system and "Be brief." in system
    tool_msg = next(m for m in fake.calls[1]["messages"] if m["role"] == "tool")
    assert "1. changed" in tool_msg["content"]
    assert client.delete("/api/skills/read-staff").status_code == 204
    assert client.get("/api/skills/read-staff").status_code == 404


# ---------------------------------------------------------------- schedules
def test_schedule_lifecycle_preview_and_run_now(client, fake, site):
    agent = make_local_agent(client)
    prev = client.post("/api/schedules/preview", json={"trigger": {"type": "cron", "expr": "0 8 * * 1-5"},
                                                       "timezone": "America/New_York", "count": 3}).json()
    assert len(prev["next"]) == 3 and "08:00" in prev["description"] and prev["next"][0].endswith(("-05:00", "-04:00"))
    bad = client.post("/api/schedules/preview", json={"trigger": {"type": "cron", "expr": "bad"}})
    assert bad.status_code == 200 and bad.json()["error"] and bad.json()["next"] == []
    assert "at least" in client.post("/api/schedules/preview", json={"trigger": {"type": "interval", "seconds": 5}}).json()["error"]
    body = {"name": "Home check", "agent_id": agent["id"], "task": "Read the home page", "start_url": site.base + "/",
            "trigger": {"type": "interval", "seconds": 3600}, "timezone": "UTC"}
    s = client.post("/api/schedules", json=body)
    assert s.status_code == 201
    s = s.json()
    assert s["enabled"] and s["next_run_at"] and s["created_by"] == "user" and s["agent_name"] == "Local test agent"
    assert client.get("/api/status").json()["scheduler"]["jobs"] == 1
    off = client.post(f"/api/schedules/{s['id']}/toggle", json={"enabled": False}).json()
    assert off["enabled"] is False and off["next_run_at"] is None
    assert client.get("/api/status").json()["scheduler"]["jobs"] == 0
    fake.push(DONE("ran"))
    run_id = client.post(f"/api/schedules/{s['id']}/run").json()["run_id"]
    run = wait_run(client, run_id)
    assert run["schedule_id"] == s["id"] and run["status"] == "done" and run["trigger"] == "manual"
    after = client.get(f"/api/schedules/{s['id']}").json()
    assert after["run_count"] == 1 and after["last_status"] == "done" and after["last_run_id"] == run_id
    upd = client.put(f"/api/schedules/{s['id']}", json={"trigger": {"type": "cron", "expr": "*/15 * * * *"}, "enabled": True}).json()
    assert upd["trigger"]["expr"] == "*/15 * * * *" and upd["next_run_at"]
    assert client.delete(f"/api/agents/{agent['id']}").status_code == 409        # in use by a schedule
    assert client.delete(f"/api/schedules/{s['id']}").status_code == 204
    assert client.get("/api/schedules").json() == []


def test_scheduler_actually_fires(client, fake, site):
    agent = make_local_agent(client)
    fake.push(DONE("scheduled"))
    now = time.time()
    from datetime import datetime, timedelta
    at = (datetime.now() + timedelta(seconds=2)).replace(microsecond=0).isoformat()
    tz = client.get("/api/settings").json()["values"]["timezone"]
    s = client.post("/api/schedules", json={"name": "soon", "agent_id": agent["id"], "task": "t", "start_url": site.base + "/",
                                            "trigger": {"type": "once", "at": at}, "timezone": tz}).json()
    deadline = time.time() + 30
    run_id = None
    while time.time() < deadline:
        cur = client.get(f"/api/schedules/{s['id']}").json()
        if cur["last_run_id"]:
            run_id = cur["last_run_id"]
            break
        time.sleep(0.3)
    assert run_id, "scheduled run never fired"
    run = wait_run(client, run_id)
    assert run["trigger"] == "schedule" and run["status"] == "done"
    final = client.get(f"/api/schedules/{s['id']}").json()
    assert final["enabled"] is False and final["next_run_at"] is None            # one-off disables itself


# ---------------------------------------------------------------- chat + approvals
def test_chat_proposes_schedule_then_approval_creates_it(client, fake):
    conv = client.post("/api/conversations", json={}).json()
    fake.push(
        {"content": "I'll set that up.", "calls": [("propose_schedule", {
            "name": "Morning HN digest", "task": "Open Hacker News and list the top 5 stories", "schedule_type": "cron",
            "cron": "0 8 * * 1-5", "timezone": "America/New_York"})], "prompt": 900, "cached": 0, "out": 60},
        {"content": "Proposed: weekdays 08:00. Please approve the card.", "prompt": 1100, "cached": 900, "out": 15})
    events = read_sse(client, "POST", f"/api/conversations/{conv['id']}/messages",
                      {"content": "Every weekday at 8am give me the top 5 HN stories", "thinking": False})
    types = [e["type"] for e in events]
    assert types.count("message_start") == 2 and "tool_call" in types and "tool_result" in types
    assert "action_proposed" in types and types[-1] == "done"
    assert any(e["type"] == "token" and e["channel"] == "content" for e in events)
    action = next(e for e in events if e["type"] == "action_proposed")["action"]
    assert action["kind"] == "create_schedule" and action["status"] == "pending" and "Morning HN digest" in action["summary"]
    ends = [e for e in events if e["type"] == "llm_end"]
    assert ends[0]["prompt_tokens"] == 900 and ends[1]["cached_tokens"] == 900
    assert client.get("/api/schedules").json() == []                              # nothing created yet
    assert client.get("/api/status").json()["pending_actions"] == 1

    msgs = client.get(f"/api/conversations/{conv['id']}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "assistant"]
    assert msgs[2]["action_id"] == action["id"] and msgs[1]["stats"]["completion_tokens"] == 60
    assert client.get("/api/conversations").json()[0]["title"].startswith("Every weekday")

    decided = client.post(f"/api/actions/{action['id']}/approve", json={}).json()
    assert decided["status"] == "approved" and decided["result"]["schedule_id"]
    sched = client.get("/api/schedules").json()
    assert len(sched) == 1 and sched[0]["created_by"] == "assistant" and sched[0]["timezone"] == "America/New_York"
    assert sched[0]["next_run_at"] and sched[0]["trigger"] == {"type": "cron", "expr": "0 8 * * 1-5"}
    assert client.post(f"/api/actions/{action['id']}/approve", json={}).status_code == 409


def test_chat_bad_proposal_goes_back_to_model_and_reject_flow(client, fake):
    conv = client.post("/api/conversations", json={}).json()
    fake.push({"calls": [("propose_schedule", {"name": "x", "task": "t", "schedule_type": "cron", "cron": "every day"})]},
              {"calls": [("propose_memory", {"content": "User prefers HN", "tags": ["prefs"]})]},
              {"content": "ok"})
    events = read_sse(client, "POST", f"/api/conversations/{conv['id']}/messages", {"content": "go"})
    results = [e for e in events if e["type"] == "tool_result"]
    assert results[0]["ok"] is False and "cron" in results[0]["result"].lower()
    prop = next(e for e in events if e["type"] == "action_proposed")["action"]
    assert prop["kind"] == "save_memory"
    assert client.post(f"/api/actions/{prop['id']}/reject").json()["status"] == "rejected"
    assert client.get("/api/memories").json() == []


def test_auto_approve_setting_and_assistant_run_agent(client, fake, site):
    client.put("/api/settings", json={"values": {"auto_approve_assistant_actions": True}})
    conv = client.post("/api/conversations", json={}).json()
    fake.push({"calls": [("propose_skill", {"name": "greeter", "description": "Say hi", "body": "Say hi politely."})]},
              {"content": "created"})
    events = read_sse(client, "POST", f"/api/conversations/{conv['id']}/messages", {"content": "make a skill"})
    action = next(e for e in events if e["type"] == "action_proposed")["action"]
    assert action["status"] == "approved"
    assert client.get("/api/skills/greeter").json()["created_by"] == "assistant"

    agent = make_local_agent(client, name="Runner")
    fake.calls.clear()
    fake.push({"calls": [("run_agent", {"agent": "runner", "task": "say hello", "start_url": site.base + "/"})]},
              {"content": "started"}, DONE("hello"))
    events = read_sse(client, "POST", f"/api/conversations/{conv['id']}/messages", {"content": "run it"})
    started = next(e for e in events if e["type"] == "run_started")
    run = wait_run(client, started["run_id"])
    assert run["trigger"] == "chat" and run["result"] == "hello" and run["agent_name"] == "Runner"


def test_global_event_stream_has_status_first(client):
    import json as _json
    with client.stream("GET", "/api/events") as resp:
        for line in resp.iter_lines():
            if line.startswith("data:"):
                ev = _json.loads(line[5:])
                assert ev["type"] == "status" and ev["status"]["llm"]["healthy"] is True
                assert [s["role"] for s in ev["status"]["llm"]["slots"]] == ["agent", "extract", "chat"]
                break


def test_mcp_connector_tools(client, svc, tmp_path):
    import json, sys, textwrap
    srv = tmp_path / "srv.py"
    srv.write_text(textwrap.dedent('''
        from mcp.server.mcpserver import MCPServer
        m = MCPServer("t")
        @m.tool()
        def add(a: int, b: int) -> int:
            """Add two numbers."""
            return a + b
        m.run()
    '''))
    svc.mcp.config_path.write_text(json.dumps({"mcpServers": {"calc": {"command": sys.executable, "args": [str(srv)]}}}))
    r = client.post("/api/mcp/reload").json()
    assert r["servers"][0]["state"] == "connected", r
    assert "mcp_calc_add" in [t["name"] for t in client.get("/api/tools").json()]


def test_mcp_server_crud(client, tmp_path):
    import sys
    srv = tmp_path / "s.py"
    srv.write_text("from mcp.server.mcpserver import MCPServer\nm = MCPServer('t')\n@m.tool()\ndef ping() -> str:\n    'p'\n    return 'pong'\nm.run()\n")
    assert client.put("/api/mcp/servers/bad name", json={"command": "x"}).status_code in (404, 422)
    assert client.put("/api/mcp/servers/x", json={}).status_code == 422
    r = client.put("/api/mcp/servers/demo", json={"command": sys.executable, "args": [str(srv)]}).json()
    s = next(x for x in r["servers"] if x["name"] == "demo")
    assert s["name"] == "demo" and s["state"] == "connected" and s["tool_names"] == ["mcp_demo_ping"]
    assert "mcp_demo_ping" in [t["name"] for t in client.get("/api/tools").json()]
    r = client.put("/api/mcp/servers/demo", json={"command": sys.executable, "args": [str(srv)], "disabled": True}).json()
    assert next(x for x in r["servers"] if x["name"] == "demo")["state"] == "disabled"
    assert "mcp_demo_ping" not in [t["name"] for t in client.get("/api/tools").json()]
    assert "demo" not in [x["name"] for x in client.delete("/api/mcp/servers/demo").json()["servers"]]


# ---------------------------------------------------------------- variables
def test_variables_api_masks_secrets(client):
    r = client.put("/api/variables/API_BASE", json={"value": "https://x.test", "description": "base"}).json()
    assert r["value"] == "https://x.test" and not r["secret"]
    s = client.put("/api/variables/TOKEN", json={"value": "s3cr3t-value", "secret": True, "domains": ["Example.com"]}).json()
    assert s["value"] is None and s["has_value"] and s["domains"] == ["example.com"]
    assert "s3cr3t-value" not in client.get("/api/variables").text
    # editing metadata without a value keeps the stored secret
    client.put("/api/variables/TOKEN", json={"secret": True, "description": "d"})
    assert client.put("/api/variables/NEW", json={"secret": True}).status_code == 422
    assert client.put("/api/variables/bad name", json={"value": "x"}).status_code in (404, 422)
    assert client.delete("/api/variables/TOKEN").status_code == 204
    assert client.delete("/api/variables/TOKEN").status_code == 404


def test_variable_substitution_and_redaction():
    from atom.variables import VariableSet
    vs = VariableSet({"USER": {"value": "bob", "secret": False, "description": "", "domains": []},
                      "PW": {"value": "hunter2!", "secret": True, "description": "", "domains": ["example.com"]}})
    a, e = vs.apply("type", {"ref": "e1", "text": "{{PW}}"}, "https://app.example.com/login")
    assert a["text"] == "hunter2!" and e is None
    _, e = vs.apply("type", {"text": "{{PW}}"}, "https://evil.test/")
    assert e and "example.com" in e
    _, e = vs.apply("find", {"query": "{{PW}}"}, "https://example.com")
    assert e and "secret" in e
    assert vs.apply("find", {"query": "{{USER}}"}, None)[0]["query"] == "bob"
    assert vs.apply("note", {"text": "{{PW}}"}, None)[0]["text"] == "{{PW}}"
    assert vs.redact("typed hunter2! ok") == "typed {{PW}} ok"
    assert "hunter2!" not in vs.prompt_section() and "bob" in vs.prompt_section()


# ---------------------------------------------------------------- connectors (gmail)
RAW = (b"From: Bob <bob@example.com>\r\nTo: me@gmail.com\r\nSubject: Hello there\r\nDate: Mon, 1 Jan 2026 10:00:00 +0000\r\n"
       b"Message-ID: <abc@x>\r\nContent-Type: text/plain\r\n\r\nSee you at noon.\r\n")


class FakeIMAP:
    sent_search: list = []

    def __init__(self, *a, **k): pass
    def login(self, u, p): assert p == "abcdefghijklmnop"          # spaces stripped
    def select(self, folder, readonly=False): return "OK", [b"2"]
    def logout(self): pass

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            FakeIMAP.sent_search.append(args)
            return "OK", [b"5 7"]
        if "HEADER.FIELDS" in args[1]:
            return "OK", [(b"1 (UID 7 BODY[HEADER.FIELDS (FROM SUBJECT)] {10}", RAW), b")",
                          (b"2 (UID 5 BODY[HEADER.FIELDS (FROM SUBJECT)] {10}", RAW), b")"]
        return "OK", [(b"1 (UID 7 BODY[] {10}", RAW), b")"]


def _gmail(client, allow_send=False):
    return client.put("/api/connectors/work", json={"type": "gmail", "enabled": True, "config": {
        "email": "me@gmail.com", "app_password": "abcd efgh ijkl mnop", "allow_send": allow_send}})


def test_gmail_connector_config_masks_secret_and_registers_tools(client, svc, _memory_keyring):
    r = _gmail(client)
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["state"] == "ready" and "app_password" not in item["config"] and item["has_secret"]["app_password"]
    assert "abcd" not in client.get("/api/connectors").text
    assert [t["key"] for t in r.json()["types"][0]["fields"]] == ["email", "client_id", "client_secret", "app_password", "allow_send"]
    assert "abcd" not in str(svc.db.all("SELECT * FROM connectors")[0]["config"])          # secret is not in the DB
    assert _memory_keyring.get_password("atom-connector", "work:app_password") == "abcd efgh ijkl mnop"
    names = {t["name"] for t in client.get("/api/tools").json()}
    assert {"gmail_work_search", "gmail_work_read"} <= names and "gmail_work_send" not in names
    # editing with a blank password keeps it; enabling sending adds the send tool
    r = client.put("/api/connectors/work", json={"type": "gmail", "config": {"email": "me@gmail.com", "allow_send": True}})
    assert r.json()["items"][0]["state"] == "ready"
    assert "gmail_work_send" in {t["name"] for t in client.get("/api/tools").json()}
    assert client.put("/api/connectors/x", json={"type": "nope"}).status_code == 422
    assert client.put("/api/connectors/x", json={"type": "gmail", "config": {"email": "bad", "app_password": "p"}}).status_code == 422
    assert client.delete("/api/connectors/work").json()["items"] == []
    assert _memory_keyring.get_password("atom-connector", "work:app_password") is None
    assert client.delete("/api/connectors/work").status_code == 404


def test_gmail_tools_search_read_send(client, svc, monkeypatch):
    import asyncio
    import smtplib
    import imaplib
    from atom.connectors import gmail as g
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    sent = {}

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def login(self, u, p): pass
        def send_message(self, msg, to_addrs): sent.update(msg=msg, to=to_addrs)

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    _gmail(client, allow_send=True)
    tools = svc.connectors.tools
    ctx = type("C", (), {"settings": svc.settings.effective()})()
    out = asyncio.run(tools["gmail_work_search"].handler(ctx, {"query": "from:bob is:unread"}))
    assert out.ok and "id=7" in out.text and "Hello there" in out.text and out.text.index("id=7") < out.text.index("id=5")
    assert FakeIMAP.sent_search[-1] == ("X-GM-RAW", '"from:bob is:unread"')
    out = asyncio.run(tools["gmail_work_read"].handler(ctx, {"id": "7"}))
    assert "See you at noon." in out.text and "<email>" in out.text
    from atom.browser.session import ActionError
    import pytest
    with pytest.raises(ActionError):
        asyncio.run(tools["gmail_work_read"].handler(ctx, {"id": "7 ALL"}))
    out = asyncio.run(tools["gmail_work_send"].handler(ctx, {"to": "a@b.com", "body": "hi", "reply_to_id": "7"}))
    assert sent["to"] == ["a@b.com"] and sent["msg"]["Subject"] == "Re: Hello there" and sent["msg"]["In-Reply-To"] == "<abc@x>"
    with pytest.raises(ActionError):
        asyncio.run(tools["gmail_work_send"].handler(ctx, {"to": "a@b.com\nBcc: x@y.com", "subject": "s", "body": "b"}))
    assert client.post("/api/connectors/work/test").json()["ok"] is True


def test_gmail_oauth_sign_in_flow(client, svc, monkeypatch, _memory_keyring):
    import asyncio
    import imaplib
    from urllib.parse import parse_qs, urlparse
    from atom.connectors import oauth

    r = client.put("/api/connectors/g", json={"type": "gmail", "config": {"email": "me@gmail.com", "client_id": "cid", "client_secret": "csec"}})
    it = r.json()["items"][0]
    assert it["state"] == "needs_auth" and not it["signed_in"]
    assert client.put("/api/connectors/bad", json={"type": "gmail", "config": {"email": "me@gmail.com"}}).status_code == 422
    start = client.post("/api/connectors/g/oauth/start").json()
    q = parse_qs(urlparse(start["auth_url"]).query)
    assert q["client_id"] == ["cid"] and q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
    assert q["redirect_uri"][0].endswith("/api/oauth/callback") and q["scope"] == ["https://mail.google.com/"]
    state = q["state"][0]
    assert "failed" in client.get("/api/oauth/callback", params={"state": "bogus", "code": "c"}).text

    class Resp:
        status_code, headers = 200, {"content-type": "application/json"}
        def json(self): return {"refresh_token": "rt-1", "access_token": "at-1", "expires_in": 3600}

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, data):
            assert data["code"] == "the-code" and data["code_verifier"] and data["client_secret"] == "csec"
            return Resp()

    monkeypatch.setattr(oauth.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(oauth.httpx, "post", lambda url, **k: Resp())
    assert "Signed in" in client.get("/api/oauth/callback", params={"state": state, "code": "the-code"}).text
    it = client.get("/api/connectors").json()["items"][0]
    assert it["state"] == "ready" and it["signed_in"] and "gmail_g_search" in it["tool_names"]
    assert _memory_keyring.get_password("atom-connector", "g:oauth_refresh_token") == "rt-1"
    assert "rt-1" not in str(svc.db.all("SELECT * FROM connectors")[0]["config"])
    assert "rt-1" not in client.get("/api/connectors").text

    used = {}

    class OAuthIMAP(FakeIMAP):
        def authenticate(self, mech, fn): used["mech"], used["auth"] = mech, fn(b"").decode()
    monkeypatch.setattr(imaplib, "IMAP4_SSL", OAuthIMAP)
    ctx = type("C", (), {"settings": svc.settings.effective()})()
    out = asyncio.run(svc.connectors.tools["gmail_g_search"].handler(ctx, {"query": "x"}))
    assert out.ok and used["mech"] == "XOAUTH2" and used["auth"] == "user=me@gmail.com\x01auth=Bearer at-1\x01\x01"
    assert client.post("/api/connectors/g/oauth/signout").json()["items"][0]["state"] == "needs_auth"
    assert _memory_keyring.get_password("atom-connector", "g:oauth_refresh_token") is None


def test_projects_group_chats_and_set_folder(client, tmp_path):
    folder = tmp_path / "proj"
    folder.mkdir()
    assert client.post("/api/projects", json={"name": " "}).status_code == 422
    assert client.post("/api/projects", json={"name": "X", "folder": str(tmp_path / "nope")}).status_code == 422
    p = client.post("/api/projects", json={"name": "Site", "folder": str(folder)}).json()
    assert p["folder"] == str(folder.resolve())
    c = client.post("/api/conversations", json={"project_id": p["id"]}).json()
    assert c["project_id"] == p["id"]
    assert client.post("/api/conversations", json={"project_id": "nope"}).status_code == 404
    assert client.get(f"/api/conversations/{c['id']}").json()["project_id"] == p["id"]
    assert client.get("/api/projects").json()[0]["chat_count"] == 1
    other = client.post("/api/conversations", json={}).json()
    client.put(f"/api/conversations/{other['id']}", json={"project_id": p["id"]})
    assert client.get("/api/projects").json()[0]["chat_count"] == 2
    upd = client.put(f"/api/projects/{p['id']}", json={"name": "Site 2", "folder": ""}).json()
    assert upd["name"] == "Site 2" and upd["folder"] is None
    assert client.delete(f"/api/projects/{p['id']}").status_code == 204
    chats = {x["id"]: x["project_id"] for x in client.get("/api/conversations").json()}
    assert chats == {c["id"]: None, other["id"]: None}


def test_user_and_project_skills(client, tmp_path):
    folder = tmp_path / "proj"
    (folder / ".agents" / "skills" / "deploy").mkdir(parents=True)
    (folder / ".agents" / "skills" / "deploy" / "SKILL.md").write_text(
        "---\ndescription: Ship it\nlicense: MIT\n---\nrun make deploy\n")
    proj = client.post("/api/projects", json={"name": "P", "folder": str(folder)}).json()
    client.post("/api/skills", json={"name": "greet", "description": "say hi", "body": "hi"})
    # project skills only show up with the project; user ones are always there
    assert [s["name"] for s in client.get("/api/skills").json() if s["scope"] != "builtin"] == ["greet"]
    got = {s["name"]: s for s in client.get(f"/api/skills?project_id={proj['id']}").json()}
    assert got["deploy"]["scope"] == "project" and got["greet"]["scope"] == "user"
    # create at project level -> <folder>/.agents/skills
    r = client.post(f"/api/skills?project_id={proj['id']}", json={"name": "lint", "description": "d", "body": "b", "scope": "project"})
    assert r.status_code == 201 and (folder / ".agents" / "skills" / "lint" / "SKILL.md").is_file()
    assert client.post("/api/skills", json={"name": "x", "description": "d", "body": "b", "scope": "project"}).status_code == 422
    # editing an external skill keeps its extra frontmatter
    client.put(f"/api/skills/deploy?project_id={proj['id']}", json={"body": "run make ship"})
    assert "license: MIT" in (folder / ".agents" / "skills" / "deploy" / "SKILL.md").read_text()
    # a project skill shadows a user skill of the same name
    client.post(f"/api/skills?project_id={proj['id']}", json={"name": "greet", "description": "p", "body": "project hi", "scope": "project"})
    assert client.get(f"/api/skills/greet?project_id={proj['id']}").json()["body"] == "project hi"
    assert client.get("/api/skills/greet").json()["body"] == "hi"
    assert client.delete(f"/api/skills/lint?project_id={proj['id']}").status_code == 204


# ---------------------------------------------------------------- chat modes
def test_plan_mode_is_read_only(client, fake):
    client.put("/api/settings", json={"values": {"terminal_enabled": True}})
    conv = client.post("/api/conversations", json={}).json()
    fake.push(
        {"calls": [("run_command", {"command": "rm -rf build"}), ("run_command", {"command": "git status | head"}),
                   ("run_agent", {"task": "x"}), ("propose_memory", {"content": "x"})]},
        {"content": "Plan: 1. ..."})
    events = read_sse(client, "POST", f"/api/conversations/{conv['id']}/messages",
                      {"content": "clean up", "mode": "plan"})
    results = [e for e in events if e["type"] == "tool_result"]
    assert [r["ok"] for r in results][:1] == [False] and "Plan mode" in results[0]["result"]
    assert results[1]["ok"] is True                              # read-only command is allowed
    assert all(not r["ok"] for r in results[2:])
    offered = fake.calls[0]["tools"]
    assert "run_agent" not in offered and not any(n.startswith("propose_") for n in offered) and "run_command" in offered
    assert "PLAN" in fake.calls[0]["messages"][0]["content"]
    assert client.get("/api/status").json()["pending_actions"] == 0


def test_manual_mode_asks_before_acting(client, fake):
    import asyncio
    from atom.assistant import Assistant

    class Call:
        id, name, arguments = "c1", "run_command", {"command": "ls"}

    async def go(approve):
        a = Assistant(client.app.state.svc) if hasattr(client.app.state, "svc") else Assistant(None)
        q: asyncio.Queue = asyncio.Queue()
        t = asyncio.create_task(a._gate(Call, "manual", q, True))
        ev = await q.get()
        assert ev["type"] == "approval_required" and ev["id"] == "c1"
        assert a.decide("c1", approve)
        return await t

    assert asyncio.run(go(True)) is None
    assert "denied" in asyncio.run(go(False))
    assert client.post("/api/chat/approvals/nope", json={"approve": True}).status_code == 404


def test_mode_validation_and_noninteractive_manual(client):
    conv = client.post("/api/conversations", json={}).json()
    r = client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "hi", "mode": "yolo"})
    assert r.status_code == 422 or r.status_code == 400


def test_conversation_context_usage(client, fake):
    conv = client.post("/api/conversations", json={}).json()
    empty = client.get(f"/api/conversations/{conv['id']}/context").json()
    assert empty["exact"] is False and empty["limit"] == 32768 and empty["source"] == "server"
    assert empty["budget"] == 32768 - empty["reserve"]
    fake.push({"content": "hi", "prompt": 4000, "cached": 0, "out": 100})
    read_sse(client, "POST", f"/api/conversations/{conv['id']}/messages", {"content": "hello"})
    u = client.get(f"/api/conversations/{conv['id']}/context").json()
    assert u["exact"] is True and u["used"] == 4100 and 0 < u["pct"] < 1
    assert client.get("/api/conversations/nope/context").status_code == 404


def test_chat_reply_cut_off_while_thinking_retries_without_thinking(client, fake):
    conv = client.post("/api/conversations", json={}).json()
    url = f"/api/conversations/{conv['id']}/messages"
    fake.push({"reasoning": "hmm " * 20, "finish": "length", "out": 50000}, {"content": "here is the answer"})
    ev = read_sse(client, "POST", url, {"content": "hi", "thinking": True, "effort": "xhigh"})
    assert [c["think"] for c in fake.calls] == [True, False]
    assert ev[-1]["type"] == "done"
    msgs = client.get(f"/api/conversations/{conv['id']}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[-1]["content"] == "here is the answer"
    # cut off again without thinking: the user gets a visible message, not an empty reply
    fake.push({"finish": "length"})
    read_sse(client, "POST", url, {"content": "again", "thinking": False})
    last = client.get(f"/api/conversations/{conv['id']}").json()["messages"][-1]
    assert "ran out of tokens" in last["content"]


def test_builtin_blender_skill_is_listed_and_read_only(client):
    skills = {s["name"]: s for s in client.get("/api/skills").json()}
    assert skills["blender-headless"]["scope"] == "builtin"
    assert client.put("/api/skills/blender-headless", json={"body": "x"}).status_code == 422
    assert client.delete("/api/skills/blender-headless").status_code == 422


def _fake_mcp_tool(svc, name, side_effect):
    from atom.tools import ToolOutput, ToolSpec

    async def handler(ctx, a):
        return ToolOutput("rendered " + a["file"])
    svc.mcp.tools[name] = ToolSpec(name, "[blender] x", {"file": {"type": "string"}}, ["file"], handler, side_effect=side_effect)


def test_chat_can_call_mcp_tools(client, svc, fake):
    _fake_mcp_tool(svc, "mcp_blender_render", True)
    _fake_mcp_tool(svc, "mcp_blender_scene_info", False)
    conv = client.post("/api/conversations", json={}).json()
    url = f"/api/conversations/{conv['id']}/messages"
    fake.push({"calls": [("mcp_blender_render", {"file": "a.blend"})]}, {"content": "done"})
    ev = read_sse(client, "POST", url, {"content": "render it", "thinking": False})
    assert "mcp_blender_render" in fake.calls[0]["tools"]
    assert next(e for e in ev if e["type"] == "tool_result")["result"] == "rendered a.blend"
    # plan mode is read-only: side-effect MCP tools are neither offered nor run, read-only ones stay
    fake.push({"content": "plan"})
    read_sse(client, "POST", url, {"content": "plan it", "thinking": False, "mode": "plan"})
    assert "mcp_blender_render" not in fake.calls[-1]["tools"] and "mcp_blender_scene_info" in fake.calls[-1]["tools"]


def test_reply_budget():
    from atom.assistant import reply_budget
    assert reply_budget("xhigh", True) == 50000 and reply_budget("xhigh", False) == 1500


def test_chat_compacts_into_rolling_summary(client, fake):
    client.put("/api/settings", json={"values": {"chat_compact_at": 0.3}})
    conv = client.post("/api/conversations", json={}).json()
    url = f"/api/conversations/{conv['id']}/messages"
    fake.push({"content": "one", "prompt": 20000, "out": 20}, {"content": "two", "prompt": 20000, "out": 20},
              {"content": "SUMMARY TEXT"})
    ev1 = read_sse(client, "POST", url, {"content": "FIRSTMARK " + "x" * 40000})
    assert [e["summarised"] for e in ev1 if e["type"] == "compacted"] == [0]    # one turn: nothing can be folded yet
    ev2 = read_sse(client, "POST", url, {"content": "SECONDMARK " + "y" * 40000})
    types = [e["type"] for e in ev2]
    assert types.index("compact_start") < types.index("compacted") < types.index("done")
    done = next(e for e in ev2 if e["type"] == "compacted")
    assert done["summarised"] == 2 and done["summary_failed"] is False
    data = client.get(f"/api/conversations/{conv['id']}").json()
    assert data["summary"]["text"] == "SUMMARY TEXT" and data["summary"]["upto_seq"] == 2
    assert len(data["messages"]) == 4                                           # nothing is deleted
    ctx = client.get(f"/api/conversations/{conv['id']}/context").json()
    assert ctx["exact"] is False and ctx["summarised_messages"] == 2 and ctx["used"] < 20000   # ring drops
    fake.push({"content": "three"})            # the fake's default reply is a tool call, which would loop to the round cap
    read_sse(client, "POST", url, {"content": "third"})
    prompt = fake.calls[-1]["messages"]
    assert "SUMMARY TEXT" in prompt[0]["content"]
    assert not any("FIRSTMARK" in (m.get("content") or "") for m in prompt)
    assert any("SECONDMARK" in (m.get("content") or "") for m in prompt)


def test_compact_prunes_old_tool_output_without_a_model_call(client, fake):
    svc = client.app.state.svc
    conv = client.post("/api/conversations", json={}).json()
    cid = conv["id"]
    for i in range(3):
        svc.conversations.append(cid, "user", f"q{i}")
        svc.conversations.append(cid, "assistant", "", tool_calls=[{"id": f"c{i}", "name": "list_agents", "arguments": {}}])
        svc.conversations.append(cid, "tool", f"RESULT{i} " + "z" * 800, tool_call_id=f"c{i}")
        svc.conversations.append(cid, "assistant", f"a{i}")
    n_calls = len(fake.calls)
    r = client.post(f"/api/conversations/{cid}/compact", json={}).json()
    assert r["pruned"] is True and r["summarised"] == 0 and len(fake.calls) == n_calls
    tools = [m for m in svc.assistant._history(cid) if m["role"] == "tool"]
    assert [("omitted" in m["content"]) for m in tools] == [True, False, False][:len(tools)] or \
        sum("omitted" in m["content"] for m in tools) == 1
    assert "RESULT2" in tools[-1]["content"]
    assert client.post("/api/conversations/nope/compact", json={}).status_code == 404


def test_models_list_and_activate(client, svc, monkeypatch):
    monkeypatch.setattr(svc.models, "start", lambda p: None)
    monkeypatch.setattr(svc.models, "installed", lambda p: True)
    r = client.get("/api/models").json()
    assert {m["id"] for m in r["models"]} == {"qwen", "arete", "uncensored", "qwen4u"} and r["active"] == "qwen"
    r = client.post("/api/models/arete/activate").json()
    assert r["active"] == "arete"
    st = client.get("/api/status").json()["llm"]
    assert st["model"] == "arete-27b" and st["base_url"].endswith(":8081/v1")
    assert client.post("/api/models/nope/activate").status_code == 404


def test_agent_model_choice(client, svc, fake):
    a = client.post("/api/agents", json={"name": "ares", "model": "arete"}).json()
    assert a["agent"]["model"] == "arete" if "agent" in a else a["model"] == "arete"
    assert client.post("/api/agents", json={"name": "bad", "model": "gpt"}).status_code == 422


def test_local_file_preview_is_limited_to_project_folders(client, tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("elsewhere")      # the app data dir is the fixture's tmp_path, so stay out of it
    folder = tmp_path / "proj"
    (folder / "generated-images").mkdir(parents=True)
    img = folder / "generated-images" / "a.png"
    img.write_bytes(b"\x89PNG fake")
    (folder / "secret.py").write_text("x = 1")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"\x89PNG fake")
    get = lambda p: client.get("/api/local-file", params={"path": str(p)})  # noqa: E731
    assert get(img).status_code == 404                                   # no project yet
    client.post("/api/projects", json={"name": "P", "folder": str(folder)})
    r = get(img)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert get(folder / "secret.py").status_code == 404                  # not a previewable type
    assert get(outside).status_code == 404                               # outside every project folder
    assert get(folder / ".." / "outside.png").status_code == 404         # traversal


def test_local_file_survives_move_and_resolves_relative(client, svc, tmp_path_factory):
    folder = tmp_path_factory.mktemp("movedproj") / "proj"
    (folder / "generated-images").mkdir(parents=True)
    img = folder / "generated-images" / "a.png"
    img.write_bytes(b"\x89PNG unique-bytes")
    client.post("/api/projects", json={"name": "M", "folder": str(folder)})
    cid = client.post("/api/conversations", json={}).json()["id"]
    svc.conversations.append(cid, "assistant", f"made {img}")                  # the path is shown in chat -> indexed
    (folder / "images").mkdir()
    new = folder / "images" / "scene-01.png"
    img.rename(new)                                                            # model moves + renames it
    r = client.get("/api/local-file", params={"path": str(img)})
    assert r.status_code == 200 and r.content == b"\x89PNG unique-bytes"
    rel = client.get("/api/local-file", params={"path": "images/scene-01.png", "base": str(folder)})
    assert rel.status_code == 200
    assert client.get("/api/local-file", params={"path": "images/scene-01.png"}).status_code == 404   # no base
    assert client.get("/api/local-file", params={"path": "../../x.png", "base": str(folder)}).status_code == 404
    new.unlink()
    assert client.get("/api/local-file", params={"path": str(img)}).status_code == 404               # really gone


def test_stop_adopts_external_server(client, svc, monkeypatch):
    killed = []
    monkeypatch.setattr(svc.models, "external_pid", lambda p: 4242 if p == "qwen" else None)
    monkeypatch.setattr("atom.models.os.kill", lambda pid, sig: killed.append(pid))
    assert client.post("/api/models/qwen/stop").status_code == 200 and killed == [4242]
    assert client.post("/api/models/arete/stop").status_code == 409


def test_run_agent_by_name_and_chat_agent_field(client, fake, site):
    make_local_agent(client, name="AtomHealth")
    # by name, case-insensitive; default mode is require
    fake.push(DONE("logged"))
    r = client.post("/api/agents/run", json={"agent": "atomhealth", "task": "log it", "start_url": site.base + "/"})
    assert r.status_code == 202 and r.json()["agent"] == "AtomHealth"
    run = wait_run(client, r.json()["run_id"])
    assert run["trigger"] == "api" and run["result"] == "logged"
    # missing agent: require -> 404, prefer -> 200 with no run, bad mode / missing fields -> 422
    assert client.post("/api/agents/run", json={"agent": "nope", "task": "x"}).status_code == 404
    r = client.post("/api/agents/run", json={"agent": "nope", "task": "x", "agent_mode": "prefer"})
    assert r.status_code == 200 and r.json() == {"agent": None, "fallback": "not_found", "run_id": None}
    assert client.post("/api/agents/run", json={"agent": "AtomHealth", "task": "x", "agent_mode": "maybe"}).status_code == 422
    assert client.post("/api/agents/run", json={"task": "x"}).status_code == 422
    assert client.post("/api/agents/run", json={"agent": "AtomHealth"}).status_code == 422

    # chat: agent present -> JSON 202 with run id (no SSE); missing + prefer -> normal chat with fallback header
    conv = client.post("/api/conversations", json={}).json()
    fake.push(DONE("from chat"))
    r = client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "go", "agent": "AtomHealth"})
    assert r.status_code == 202 and r.json()["agent"] == "AtomHealth"
    assert wait_run(client, r.json()["run_id"])["trigger"] == "api"
    fake.push({"content": "plain reply"})
    with client.stream("POST", f"/api/conversations/{conv['id']}/messages", json={"content": "hi", "agent": "Ghost"}) as resp:
        assert resp.status_code == 200 and resp.headers["x-atom-agent-fallback"] == "not_found"
        assert "plain reply" in "".join(resp.iter_text())
    r = client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "x", "agent": "Ghost", "agent_mode": "require"})
    assert r.status_code == 404


def test_api_call_log(client):
    client.get("/api/agents")                                           # external read: logged
    client.get("/api/agents", headers={"Referer": "http://testserver/runs"})   # dashboard read: not logged
    client.get("/api/status")                                           # polling endpoint: never logged
    client.post("/api/agents/run", json={"agent": "nope", "task": "x", "agent_mode": "require"})
    items = client.get("/api/calls").json()["items"]
    assert [(c["method"], c["path"]) for c in items][:2] == [("POST", "/api/agents/run"), ("GET", "/api/agents")]
    assert items[0]["status"] == 404 and items[1]["client"] == "external"
    assert client.get("/api/calls?failed=true").json()["total"] == 1


def test_partial_reply_draft_is_recovered_after_a_hard_kill(client, svc):
    conv = client.post("/api/conversations", json={}).json()
    a = svc.assistant
    a._save_draft(conv["id"], {"content": "half an answer", "reasoning": "thinking so far"})
    assert a._draft_file(conv["id"]).exists()
    a._recover_drafts()
    msgs = client.get(f"/api/conversations/{conv['id']}").json()["messages"]
    assert msgs[-1]["role"] == "assistant" and "half an answer" in msgs[-1]["content"] and msgs[-1]["reasoning"] == "thinking so far"
    assert "interrupted" in msgs[-1]["content"] and not a._draft_file(conv["id"]).exists()
    a._recover_drafts()                                   # nothing left: no duplicate message
    assert len(client.get(f"/api/conversations/{conv['id']}").json()["messages"]) == len(msgs)


def test_resume_watcher_picks_up_a_file_written_after_startup(client, svc, fake):
    import json
    import asyncio
    import atom.assistant as am
    conv = client.post("/api/conversations", json={}).json()
    seen = []

    async def fake_resume(items):
        seen.extend(items)
    svc.assistant._resume_all = fake_resume

    async def go():
        t = asyncio.create_task(svc.assistant._watch_interrupted())
        await asyncio.sleep(0.2)                           # the old server writes its file late
        svc.assistant._interrupted_file().write_text(json.dumps([{"conv_id": conv["id"], "workdir": None}]))
        await asyncio.sleep(3.5)
        t.cancel()
    old = (am.RESUME_WATCH_S, am.DRAFT_GRACE_S)
    am.RESUME_WATCH_S, am.DRAFT_GRACE_S = 30, 0
    try:
        asyncio.run(go())
    finally:
        am.RESUME_WATCH_S, am.DRAFT_GRACE_S = old
    assert seen and seen[0]["conv_id"] == conv["id"]


def test_chat_turn_that_hits_the_round_cap_says_so(client, fake):
    client.put("/api/settings", json={"values": {"chat_max_rounds": 3}})
    conv = client.post("/api/conversations", json={}).json()
    fake.push(*[{"calls": [("get_current_time", {})]} for _ in range(5)])
    ev = read_sse(client, "POST", f"/api/conversations/{conv['id']}/messages", {"content": "go", "thinking": False})
    assert len(fake.calls) == 3 and ev[-1]["type"] == "done"
    last = client.get(f"/api/conversations/{conv['id']}").json()["messages"][-1]
    assert last["role"] == "assistant" and "Paused after 3 tool rounds" in last["content"]
    # a normal turn that finishes in time has no such note
    client.put("/api/settings", json={"values": {"chat_max_rounds": 24}})
    fake.push({"content": "hello"})
    read_sse(client, "POST", f"/api/conversations/{conv['id']}/messages", {"content": "hi", "thinking": False})
    assert client.get(f"/api/conversations/{conv['id']}").json()["messages"][-1]["content"] == "hello"
