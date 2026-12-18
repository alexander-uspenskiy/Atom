"""Headless Blender MCP server: runs the real server over stdio (skipped when Blender is not installed)."""
import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

BLENDER = shutil.which("blender") or ("/Applications/Blender.app/Contents/MacOS/Blender"
                                      if Path("/Applications/Blender.app").exists() else None)
pytestmark = pytest.mark.skipif(not BLENDER, reason="Blender not installed")


def _text(res):
    return "\n".join(getattr(c, "text", "") for c in res.content)


def test_blender_mcp_roundtrip(tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        env = {**os.environ, "ATOM_BLENDER_DIR": str(tmp_path), "ATOM_BLENDER_BIN": BLENDER}
        params = StdioServerParameters(command=sys.executable, args=["-m", "atom.blender_mcp"], env=env)
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            assert {"run_python", "render", "convert", "scene_info"} <= names
            out = _text(await s.call_tool("run_python", {"code": (
                "bpy.ops.object.select_all(action='SELECT'); bpy.ops.object.delete()\n"
                "bpy.ops.mesh.primitive_uv_sphere_add(radius=1)\n"
                "bpy.ops.object.camera_add(location=(0,-6,0), rotation=(math.pi/2,0,0)); bpy.context.scene.camera = bpy.context.object\n"
                "bpy.ops.object.light_add(type='SUN')\nprint('ok')"), "save_as": "s.blend"}))
            assert "saved s.blend" in out
            info = _text(await s.call_tool("scene_info", {"blend_file": "s.blend"}))
            assert "Sphere" in info and "CAMERA" in info
            out = _text(await s.call_tool("render", {"blend_file": "s.blend", "output": "r.png",
                        "engine": "BLENDER_WORKBENCH", "width": 64, "height": 64}))
            assert (tmp_path / "r.png").exists(), out
            out = _text(await s.call_tool("convert", {"input": "s.blend", "output": "s.glb"}))
            assert (tmp_path / "s.glb").exists(), out
            other = tmp_path / "proj"
            other.mkdir()
            out = _text(await s.call_tool("run_python", {"code": "print('hi')", "save_as": "p.blend", "workdir": str(other)}))
            assert (other / "p.blend").exists() and not (tmp_path / "p.blend").exists(), out
            bad = await s.call_tool("run_python", {"code": "x", "blend_file": "../etc"})
            assert bad.is_error

    asyncio.run(go())


def test_mcp_manager_injects_project_workdir_and_hides_it(tmp_path):
    from atom.config import Settings
    from atom.mcp import McpManager
    from atom.tools import ToolContext

    async def go():
        cfg = tmp_path / "mcp.json"
        cfg.write_text(json.dumps({"mcpServers": {"blender": {"command": sys.executable, "args": ["-m", "atom.blender_mcp"],
                       "cwd": str(Path(__file__).resolve().parent.parent), "env": {"ATOM_BLENDER_BIN": BLENDER,
                       "ATOM_BLENDER_DIR": str(tmp_path / "default")}}}}))
        m = McpManager(cfg)
        await m.start()
        try:
            spec = m.tools["mcp_blender_run_python"]
            assert "workdir" not in spec.properties and "workdir" not in spec.required
            s = Settings(data_dir=tmp_path / "data")
            proj = tmp_path / "project"
            proj.mkdir()
            out = await spec.handler(ToolContext(session=None, llm=None, settings=s, workdir=str(proj)),
                                     {"code": "print('x')", "save_as": "a.blend"})
            assert (proj / "a.blend").exists(), out.text
            out = await spec.handler(ToolContext(session=None, llm=None, settings=s), {"code": "print('x')", "save_as": "b.blend"})
            assert (tmp_path / "data" / "workspace" / "b.blend").exists(), out.text      # no project: default folder
        finally:
            await m.shutdown()

    asyncio.run(go())
