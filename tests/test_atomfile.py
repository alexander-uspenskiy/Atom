"""The `.atom` JSON file at user and project level, and the /init command."""
from __future__ import annotations

from atom import atomfile


def test_roundtrip_and_whitelist(tmp_path):
    home, proj = tmp_path / "home", tmp_path / "proj"
    proj.mkdir()
    atomfile.save(home, None, {"instructions": "Be brief.", "settings": {"chat_effort": "medium"}})
    atomfile.save(home, proj, {"instructions": "Use pytest.", "settings": {"chat_thinking": True}})
    assert (proj / ".atom").is_file() and (home / ".atom").is_file()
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
    (proj / ".atom").write_text("{ not json")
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
    assert atomfile.load(home, proj)["scratchpad"].endswith("- found: /a/b")
    p = atomfile.prompt(home, proj)
    assert "goal: X" in p and "scratchpad" in p
    assert atomfile.scratch_write(home, proj, "clear") == ""
    atomfile.scratch_write(home, None, "append", "user-level")                     # no project -> ~/.atom
    assert "user-level" in atomfile.load(home, None)["scratchpad"]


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


def test_scratch_keeps_instructions_and_migration(tmp_path):
    home = tmp_path / "h"
    old = home / ".atom"
    (old / "skills" / "s1").mkdir(parents=True)
    (old / "skills" / "s1" / "SKILL.md").write_text("x")
    (old / "atom.db").write_text("")
    (old / "atom.json").write_text('{"instructions": "keep me"}')
    atomfile.migrate_legacy(home / ".atom-skills")
    assert old.is_file() and (home / ".atom-skills" / "s1" / "SKILL.md").is_file()
    assert atomfile.load(home, None)["instructions"] == "keep me"
    atomfile.scratch_write(home, None, "replace", "pad")
    assert atomfile.load(home, None)["instructions"] == "keep me" and atomfile.scratch_read(home, None) == "pad"
    atomfile.migrate_legacy(home / ".atom-skills")                 # idempotent once it is a file


def test_migration_keeps_unknown_content(tmp_path):
    home = tmp_path / "h"
    old = home / ".atom"
    old.mkdir(parents=True)
    (old / "other.txt").write_text("keep")
    atomfile.migrate_legacy(home / ".atom-skills")
    assert old.is_dir() and (old / "other.txt").exists()
    atomfile.save(home, None, {"instructions": "i"})               # falls back to .atom/atom.json
    assert (old / "atom.json").is_file()


def test_image_dir_setting_and_move(tmp_path):
    import pytest
    from atom import imagegen
    from atom.stores import Invalid
    home, proj = tmp_path / "home", tmp_path / "proj"
    home.mkdir(); proj.mkdir()
    for bad in ("/etc", "../x", "a/../b", ".git", "~/x", ""):
        with pytest.raises(Invalid):
            atomfile.save(home, proj, {"settings": {"image_dir": bad}})
    atomfile.save(home, proj, {"settings": {"image_dir": "images"}})
    sub = atomfile.overrides(home, proj).get("image_dir")
    assert sub == "images"
    for name, subdir, where in (("a", sub, "images"), ("b", None, "images"), ("c", "../out", "images")):
        png = tmp_path / f"{name}.png"; png.write_bytes(b"x")
        img = imagegen.GeneratedImage(png, tmp_path / f"{name}.jpg", 1, 8, 8, 0.1)
        imagegen.save_to_project(img, str(proj), "A cat", subdir)
        assert img.path.parent == proj / where and img.path.exists()
    # same name again: the old file is kept, the new one gets -v2
    out = []
    for body in (b"old", b"new"):
        src = tmp_path / "20261209-000000-abc.png"; src.write_bytes(body)
        im = imagegen.GeneratedImage(src, tmp_path / "p.jpg", 1, 8, 8, 0.1)
        imagegen.save_to_project(im, str(proj), "dup", "pics")
        out.append(im.path)
    assert out[0].read_bytes() == b"old" and out[1].name.endswith("-dup-v2.png") and out[1].read_bytes() == b"new"
