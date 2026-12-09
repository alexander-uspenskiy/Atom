"""`.atom/atom.json` at user and project level, and the /init command."""
from __future__ import annotations

from atom import atomfile


def test_roundtrip_and_whitelist(tmp_path):
    home, proj = tmp_path / "home", tmp_path / "proj"
    proj.mkdir()
    atomfile.save(home, None, {"instructions": "Be brief.", "settings": {"chat_effort": "medium"}})
    atomfile.save(home, proj, {"instructions": "Use pytest.", "settings": {"chat_thinking": True}})
    assert (proj / ".atom" / "atom.json").is_file() and (home / "atom.json").is_file()
    assert atomfile.overrides(home, proj) == {"chat_effort": "medium", "chat_thinking": True}
    p = atomfile.prompt(home, proj)
    assert "Be brief." in p and "Use pytest." in p
    import pytest
    from atom.stores import Invalid
    with pytest.raises(Invalid):
        atomfile.save(home, proj, {"settings": {"terminal_restrict": False}})   # security settings are never allowed


def test_notes_merge_and_broken_file(tmp_path):
    home, proj = tmp_path / "home", tmp_path / "proj"
    proj.mkdir()
    atomfile.save(home, proj, {"instructions": "mine"})
    r = atomfile.add_notes(home, proj, ["run: pytest -q", "Run: PYTEST -q", "uses fastapi"], "from CLAUDE.md")
    assert r["added_facts"] == 2 and r["instructions_kept_existing"]
    assert atomfile.load(home, proj)["instructions"] == "mine"
    (proj / ".atom" / "atom.json").write_text("{ not json")
    assert atomfile.load(home, proj)["knowledge"] == []           # broken file never breaks chat


def test_init_expand_and_api(client, svc, tmp_path):
    assert atomfile.expand("/init").startswith("/init:") and "Focus: api" in atomfile.expand("/init api")
    assert atomfile.expand("hello /init") is None
    folder = tmp_path / "work"
    folder.mkdir()
    pid = client.post("/api/projects", json={"name": "W", "folder": str(folder)}).json()["id"]
    r = client.put(f"/api/atom?project_id={pid}", json={"instructions": "Hi", "settings": {"chat_effort": "xhigh"}})
    assert r.status_code == 200
    got = client.get(f"/api/atom?project_id={pid}").json()
    assert got["scope"] == "project" and got["instructions"] == "Hi"
    assert client.get("/api/atom").json()["scope"] == "user"
    assert client.put("/api/atom", json={"settings": {"terminal_enabled": True}}).status_code == 422
    cid = client.post("/api/conversations", json={"project_id": pid}).json()["id"]
    # terminal disabled by default -> /init is refused with a hint
    assert client.post(f"/api/conversations/{cid}/messages", json={"content": "/init"}).status_code == 422


def test_scratchpad(tmp_path):
    home, proj = tmp_path / "home", tmp_path / "proj"
    proj.mkdir()
    assert "(empty)" in atomfile.prompt(home, proj)
    atomfile.scratch_write(home, proj, "replace", "goal: X\n- [ ] step 1")
    atomfile.scratch_write(home, proj, "append", "- found: /a/b")
    assert (proj / ".atom" / "scratchpad.md").read_text().endswith("- found: /a/b\n")
    p = atomfile.prompt(home, proj)
    assert "goal: X" in p and "scratchpad" in p
    assert atomfile.scratch_write(home, proj, "clear") == ""
    atomfile.scratch_write(home, None, "append", "user-level")                     # no project -> ~/.atom
    assert (home / "scratchpad.md").is_file()


def test_scratchpad_prompt_is_frozen_per_conversation(svc, tmp_path):
    from atom.assistant import Assistant
    svc.assistant = Assistant(svc)
    folder = tmp_path / "w"
    folder.mkdir()
    cid = svc.conversations.create("t")["id"]
    home = svc.settings.effective().skills_dir.parent
    atomfile.scratch_write(home, str(folder), "replace", "v1")
    sys1 = svc.assistant._history(cid, False, str(folder))[0]["content"]
    atomfile.scratch_write(home, str(folder), "replace", "v2")
    sys2 = svc.assistant._history(cid, False, str(folder))[0]["content"]
    assert "v1" in sys1 and sys1 == sys2                      # same prefix -> prompt cache stays valid
