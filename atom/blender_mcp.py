"""Headless Blender MCP server (stdio).

Run by the MCP manager as ``python -m atom.blender_mcp``. Every tool spawns ``blender -b`` (no GUI, no add-on, no
socket), so it works on a server or a schedule. State lives in .blend files under the workspace folder
(``ATOM_BLENDER_DIR``, default ``data/blender``); file arguments are relative to it and cannot leave it.

The workspace is the ``workdir`` argument of each tool: Atom fills it in with the chat/agent's project folder, or its default
working folder (``terminal_dir``, else data/workspace) when there is none; it is hidden from the model. Without it (the server
run standalone) the folder below is used.

Env: ``ATOM_BLENDER_BIN`` (blender executable), ``ATOM_BLENDER_DIR``, ``ATOM_BLENDER_TIMEOUT`` (seconds, default 300).
"""
from __future__ import annotations

import asyncio
import functools
import json
import os
import shutil
import sys
import tempfile
from contextvars import ContextVar
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORK = Path(os.environ.get("ATOM_BLENDER_DIR") or ROOT / "data" / "blender").resolve()
_WORK: ContextVar[Path] = ContextVar("blender_work", default=DEFAULT_WORK)
TIMEOUT = float(os.environ.get("ATOM_BLENDER_TIMEOUT") or 300)
MAX_OUT = 12000
_MAC_APP = "/Applications/Blender.app/Contents/MacOS/Blender"

mcp = MCPServer("blender", instructions=(
    "Headless Blender. Files live in a workspace folder; pass relative paths. Create a scene with run_python "
    "(save_as='scene.blend'), extend it by passing blend_file, then render. In scripts, `bpy` is imported and "
    "the opened file is already loaded; print() what you need to see. Shader nodes: look up by node.type, not name."))

RO = ToolAnnotations(read_only_hint=True)


def work() -> Path:
    """The workspace for the current call: the project folder Atom passes in `workdir`, else the default folder."""
    return _WORK.get()


def _use(workdir: str | None) -> None:
    _WORK.set(Path(workdir).expanduser().resolve() if workdir else DEFAULT_WORK)


def _scoped(fn):
    """Point the call at its workspace (the `workdir` argument Atom injects) before running the tool."""
    @functools.wraps(fn)
    async def inner(*a, **k):
        _use(k.get("workdir"))
        return await fn(*a, **k)
    return inner


def _blender() -> str:
    exe = os.environ.get("ATOM_BLENDER_BIN") or shutil.which("blender") or (_MAC_APP if Path(_MAC_APP).exists() else "")
    if not exe:
        raise RuntimeError("Blender not found: install it or set ATOM_BLENDER_BIN")
    return exe


def _path(rel: str) -> Path:
    p = (work() / rel).resolve()
    if p != work() and work() not in p.parents:
        raise ValueError(f"path {rel!r} is outside the Blender workspace")
    return p


def _clean(out: str) -> str:
    keep = [ln for ln in out.splitlines()
            if ln.strip() and not ln.startswith(("Blender ", "Read prefs", "Warning: Could not find", "Blender quit"))]
    text = "\n".join(keep)
    return text if len(text) <= MAX_OUT else text[:MAX_OUT] + f"\n... [truncated {len(text) - MAX_OUT} chars]"


async def _run(args: list[str], blend_file: str | None = None, timeout: float | None = None) -> tuple[int, str]:
    work().mkdir(parents=True, exist_ok=True)
    cmd = [_blender(), "-b", "--factory-startup", "--python-exit-code", "1"]
    if blend_file:
        f = _path(blend_file)
        if not f.exists():
            raise FileNotFoundError(f"{blend_file} does not exist in the workspace")
        cmd.append(str(f))
    proc = await asyncio.create_subprocess_exec(*cmd, *args, cwd=str(work()), stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout or TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, f"Blender timed out after {timeout or TIMEOUT:.0f}s"
    return proc.returncode or 0, _clean(out.decode("utf-8", "replace"))


async def _script(code: str, blend_file: str | None = None, timeout: float | None = None) -> str:
    """Run `code` in headless Blender after `import bpy`; return its output (with the exit status when non-zero)."""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, dir=work() if work().exists() else None) as f:
        f.write("import bpy, bmesh, mathutils, math\nfrom mathutils import Vector, Matrix, Euler\n" + code)
        script = f.name
    try:
        rc, out = await _run(["--python", script], blend_file, timeout)
    finally:
        Path(script).unlink(missing_ok=True)
    return out if rc == 0 else f"[exit {rc}]\n{out}"


@mcp.tool(annotations=RO)
@_scoped
async def info(workdir: str | None = None) -> str:
    """Blender version, available render engines and the workspace folder with its files."""
    out = await _script("print(bpy.app.version_string)\n"
                        "print('engines:', [i.identifier for i in bpy.types.RenderSettings.bl_rna.properties['engine'].enum_items])")
    files = sorted(str(p.relative_to(work())) for p in work().rglob("*") if p.is_file() and not p.name.startswith("."))[:100]
    return f"{out}\nworkspace: {work()}\nfiles: {files}"


@mcp.tool()
@_scoped
async def run_python(code: str, blend_file: str | None = None, save_as: str | None = None,
                             timeout: int = 120, workdir: str | None = None) -> str:
    """Run Python (bpy, bmesh, mathutils, math imported) in headless Blender and return what it prints.

    blend_file: open this workspace .blend first (omit for a fresh default scene; delete the default cube yourself if
    unwanted). save_as: save the resulting scene to this workspace .blend (use the same name as blend_file to update it).
    Each call is a new Blender process, so state persists only through saved .blend files."""
    save = ""
    if save_as:
        target = _path(save_as)
        if target.suffix != ".blend":
            raise ValueError("save_as must end in .blend")
        target.parent.mkdir(parents=True, exist_ok=True)
        save = f"\nbpy.ops.wm.save_as_mainfile(filepath={str(target)!r})\nprint('saved', {save_as!r})\n"
    return await _script(code + save, blend_file, min(max(timeout, 5), 1800))


@mcp.tool(annotations=RO)
@_scoped
async def scene_info(blend_file: str, workdir: str | None = None) -> str:
    """Summarise a .blend: scene settings, objects (type, location, dimensions, materials), cameras, lights, animation range."""
    return await _script(r'''
import json
s = bpy.context.scene
r = s.render
print(json.dumps({"scene": s.name, "engine": r.engine, "resolution": [r.resolution_x, r.resolution_y],
    "frames": [s.frame_start, s.frame_end, s.render.fps], "camera": s.camera.name if s.camera else None,
    "world": s.world.name if s.world else None, "unit_system": s.unit_settings.system}))
for o in s.objects:
    print(json.dumps({"name": o.name, "type": o.type, "loc": [round(v, 3) for v in o.location],
        "dim": [round(v, 3) for v in o.dimensions], "parent": o.parent.name if o.parent else None,
        "materials": [m.name for m in getattr(o.data, "materials", []) if m] if o.data else [],
        "anim": bool(o.animation_data and o.animation_data.action)}))
''', blend_file)


@mcp.tool()
@_scoped
async def render(blend_file: str, output: str = "render.png", frame: int | None = None,
                         frame_end: int | None = None, engine: str | None = None, samples: int | None = None,
                         width: int | None = None, height: int | None = None, timeout: int = 600, workdir: str | None = None) -> str:
    """Render a workspace .blend to an image (or an animation when frame_end is given).

    output: workspace path (.png/.jpg/.exr; for animations a name prefix, frames get a number suffix).
    engine: e.g. BLENDER_EEVEE, CYCLES, BLENDER_WORKBENCH (default: the file's). samples: quality/speed trade-off.
    The scene needs a camera (run_python can add one)."""
    out = _path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    fmt = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".exr": "OPEN_EXR", ".webp": "WEBP"}.get(out.suffix.lower())
    anim = frame_end is not None
    code = f"""
s = bpy.context.scene
r = s.render
if not s.camera:
    raise SystemExit('scene has no camera')
if {engine!r}:
    try:
        r.engine = {engine!r}
    except TypeError as e:
        raise SystemExit(str(e))
if {samples!r}:
    for attr in ('eevee', 'cycles'):
        sub = getattr(s, attr, None)
        if sub is not None and hasattr(sub, 'taa_render_samples' if attr == 'eevee' else 'samples'):
            setattr(sub, 'taa_render_samples' if attr == 'eevee' else 'samples', {samples!r})
if {width!r}: r.resolution_x = {width!r}
if {height!r}: r.resolution_y = {height!r}
r.resolution_percentage = 100
if {fmt!r}: r.image_settings.file_format = {fmt!r}
r.filepath = {str(out.with_suffix('') if anim else out)!r}
if {anim!r}:
    s.frame_start = {frame if frame is not None else 1!r}; s.frame_end = {frame_end!r}
    bpy.ops.render.render(animation=True)
else:
    {"s.frame_set(%d)" % frame if frame is not None else "pass"}
    bpy.ops.render.render(write_still=True)
print('rendered', r.engine, r.resolution_x, 'x', r.resolution_y)
"""
    res = await _script(code, blend_file, min(max(timeout, 10), 3600))
    produced = sorted(str(p.relative_to(work())) for p in out.parent.glob(out.stem + "*") if p.is_file())
    return f"{res}\noutput files: {produced}"


@mcp.tool()
@_scoped
async def convert(input: str, output: str, workdir: str | None = None) -> str:
    """Convert/import-export between 3D formats (.blend, .glb/.gltf, .obj, .fbx, .stl, .ply, .usd/.usdz, .abc) by extension.

    input/output are workspace paths. Imports into an empty scene, exports every object."""
    src, dst = _path(input), _path(output)
    if not src.exists():
        raise FileNotFoundError(f"{input} does not exist in the workspace")
    dst.parent.mkdir(parents=True, exist_ok=True)
    code = f"""
import pathlib
src, dst = pathlib.Path({str(src)!r}), pathlib.Path({str(dst)!r})
sx, dx = src.suffix.lower(), dst.suffix.lower()
if sx == '.blend':
    bpy.ops.wm.open_mainfile(filepath=str(src))
else:
    bpy.ops.object.select_all(action='SELECT'); bpy.ops.object.delete()
    imp = {{'.glb': 'import_scene.gltf', '.gltf': 'import_scene.gltf', '.obj': 'wm.obj_import', '.fbx': 'import_scene.fbx',
           '.stl': 'wm.stl_import', '.ply': 'wm.ply_import', '.usd': 'wm.usd_import', '.usdc': 'wm.usd_import',
           '.usda': 'wm.usd_import', '.usdz': 'wm.usd_import', '.abc': 'wm.alembic_import'}}.get(sx)
    if not imp: raise SystemExit('unsupported input format ' + sx)
    grp, op = imp.split('.'); getattr(getattr(bpy.ops, grp), op)(filepath=str(src))
exp = {{'.glb': ('export_scene.gltf', {{'export_format': 'GLB'}}), '.gltf': ('export_scene.gltf', {{'export_format': 'GLTF_SEPARATE'}}),
       '.obj': ('wm.obj_export', {{}}), '.fbx': ('export_scene.fbx', {{}}), '.stl': ('wm.stl_export', {{}}),
       '.ply': ('wm.ply_export', {{}}), '.usd': ('wm.usd_export', {{}}), '.usdc': ('wm.usd_export', {{}}),
       '.usda': ('wm.usd_export', {{}}), '.usdz': ('wm.usd_export', {{}}), '.abc': ('wm.alembic_export', {{}}),
       '.blend': (None, {{}})}}.get(dx)
if not exp: raise SystemExit('unsupported output format ' + dx)
if exp[0] is None:
    bpy.ops.wm.save_as_mainfile(filepath=str(dst))
else:
    grp, op = exp[0].split('.'); getattr(getattr(bpy.ops, grp), op)(filepath=str(dst), **exp[1])
print('wrote', dst.name, dst.stat().st_size, 'bytes')
"""
    return await _script(code, None)


@mcp.tool(annotations=RO)
@_scoped
async def list_files(subdir: str = "", workdir: str | None = None) -> str:
    """List files in the Blender workspace (optionally one subfolder) with sizes."""
    base = _path(subdir)
    if not base.exists():
        return "(empty)"
    rows = [f"{p.relative_to(work())}  {p.stat().st_size}" for p in sorted(base.rglob("*")) if p.is_file()][:300]
    return "\n".join(rows) or "(empty)"


if __name__ == "__main__":
    DEFAULT_WORK.mkdir(parents=True, exist_ok=True)
    mcp.run("stdio")
