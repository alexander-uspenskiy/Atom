"""MCP connectors: connect to MCP servers (stdio or streamable HTTP) and expose their tools to agents.

Config lives in ``data/mcp.json`` using the common ``mcpServers`` format::

    {"mcpServers": {
        "fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"], "env": {}},
        "docs": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ..."}},
        "off": {"command": "x", "disabled": true}
    }}

Each remote tool becomes a ToolSpec named ``mcp_<server>_<tool>``. Results are untrusted data and are wrapped as such.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from .browser.session import ActionError
from .tools import ToolContext, ToolOutput, ToolSpec, _truncate, _wrap

ROOT = Path(__file__).resolve().parent.parent
CONNECT_TIMEOUT = 30
CALL_TIMEOUT = 100


def _slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower() or "x"


def builtin_servers() -> dict[str, dict]:
    """Servers Atom ships: headless Blender (atom/blender_mcp.py), offered when Blender is installed.
    A same-named entry in mcp.json (e.g. ``{"blender": {"disabled": true}}``) replaces it."""
    mac = "/Applications/Blender.app/Contents/MacOS/Blender"
    exe = os.environ.get("ATOM_BLENDER_BIN") or shutil.which("blender") or (mac if Path(mac).exists() else "")
    if not exe:
        return {}
    return {"blender": {"command": sys.executable, "args": ["-m", "atom.blender_mcp"], "cwd": str(ROOT),
                        "env": {"ATOM_BLENDER_BIN": exe, "PATH": os.environ.get("PATH", "")}, "builtin": True}}


class _Conn:
    def __init__(self) -> None:
        self.stop = asyncio.Event()
        self.ready = asyncio.Event()
        self.task: asyncio.Task | None = None


class McpManager:
    def __init__(self, config_path: Path):
        self.config_path = Path(config_path)
        self.tools: dict[str, ToolSpec] = {}
        self.status: dict[str, dict] = {}      # server -> {state, tools, tool_names, error}
        self._conns: dict[str, _Conn] = {}
        self._lock = asyncio.Lock()

    # ---- config file ----
    def load_config(self, builtin: bool = True) -> dict[str, dict]:
        servers = self._read_file()
        return {**builtin_servers(), **servers} if builtin else servers

    def _read_file(self) -> dict[str, dict]:
        if not self.config_path.exists():
            return {}
        try:
            data = json.loads(self.config_path.read_text())
        except ValueError as e:
            self.status["_config"] = {"state": "error", "tools": 0, "tool_names": [], "error": f"invalid JSON: {e}"}
            return {}
        servers = data.get("mcpServers", data) if isinstance(data, dict) else {}
        return {k: v for k, v in servers.items() if isinstance(v, dict)}

    def _write_config(self, servers: dict[str, dict]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n")

    # ---- lifecycle ----
    async def start(self) -> None:
        async with self._lock:
            for n in list(self._conns):
                await self._stop_one(n)
            self.status = {}
            servers = self.load_config()
            await asyncio.gather(*(self._start_one(n, c) for n, c in servers.items()))

    async def reload(self) -> None:
        await self.start()

    async def shutdown(self) -> None:
        async with self._lock:
            for n in list(self._conns):
                await self._stop_one(n)

    async def set_server(self, name: str, cfg: dict) -> None:
        """Create or replace one server (persisted), reconnecting only that one."""
        async with self._lock:
            servers = self.load_config(builtin=False)
            servers[name] = cfg
            self._write_config(servers)
            await self._stop_one(name)
            await self._start_one(name, cfg)

    async def remove_server(self, name: str) -> None:
        async with self._lock:
            servers = self.load_config(builtin=False)
            servers.pop(name, None)
            self._write_config(servers)
            await self._stop_one(name)

    async def _start_one(self, name: str, cfg: dict) -> None:
        conn = self._conns[name] = _Conn()
        conn.task = asyncio.create_task(self._serve(name, cfg, conn))
        await conn.ready.wait()

    async def _stop_one(self, name: str) -> None:
        conn = self._conns.pop(name, None)
        if conn and conn.task:
            conn.stop.set()
            await asyncio.gather(conn.task, return_exceptions=True)
        for t in (self.status.pop(name, None) or {}).get("tool_names", []):
            self.tools.pop(t, None)

    async def _serve(self, name: str, cfg: dict, conn: _Conn) -> None:
        """Owns one server's connection for its whole lifetime (anyio scopes must exit in the entering task)."""
        try:
            async with AsyncExitStack() as stack:
                await self._connect(name, cfg, stack)
                conn.ready.set()
                if self.status.get(name, {}).get("state") == "connected":
                    await conn.stop.wait()
        except BaseException as e:  # noqa: BLE001
            self.status.setdefault(name, {"state": "error", "tools": 0, "tool_names": [],
                                          "error": f"{type(e).__name__}: {str(e)[:200]}"})
        finally:
            conn.ready.set()

    async def _connect(self, name: str, cfg: dict, stack: AsyncExitStack) -> None:
        if cfg.get("disabled"):
            self.status[name] = {"state": "disabled", "tools": 0, "tool_names": [], "error": None}
            return
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):     # same task: anyio scopes must not cross tasks
                session = await self._open(cfg, stack)
                listed = await session.list_tools()
        except Exception as e:  # noqa: BLE001
            self.status[name] = {"state": "error", "tools": 0, "tool_names": [],
                                  "error": f"{type(e).__name__}: {str(e)[:200]}"}
            return
        names: list[str] = []
        for t in listed.tools:
            spec_name = f"mcp_{_slug(name)}_{_slug(t.name)}"
            schema = t.input_schema or {}
            props = dict(schema.get("properties") or {})
            inject = props.pop("workdir", None) is not None      # filled in by Atom (project folder), not by the model
            ro = bool(getattr(getattr(t, "annotations", None), "read_only_hint", False))
            self.tools[spec_name] = ToolSpec(
                spec_name, f"[{name}] {(t.description or t.name).strip()}"[:400],
                props, [r for r in (schema.get("required") or []) if r != "workdir"],
                self._handler(session, t.name, inject), side_effect=not ro)
            names.append(spec_name)
        self.status[name] = {"state": "connected", "tools": len(names), "tool_names": names, "error": None}

    async def _open(self, cfg: dict, stack: AsyncExitStack):
        from mcp import ClientSession, StdioServerParameters
        if cfg.get("url"):
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
            http = create_mcp_http_client(headers=cfg.get("headers") or None)
            read, write = await stack.enter_async_context(streamable_http_client(cfg["url"], http_client=http))
        elif cfg.get("command"):
            from mcp.client.stdio import stdio_client
            params = StdioServerParameters(command=cfg["command"], args=list(cfg.get("args") or []),
                                           env=cfg.get("env") or None, cwd=cfg.get("cwd"))
            read, write = await stack.enter_async_context(stdio_client(params))
        else:
            raise ValueError("server needs `command` or `url`")
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        return session

    @staticmethod
    def _handler(session, tool_name: str, inject_workdir: bool = False):
        async def handler(ctx: ToolContext, a: dict[str, Any]) -> ToolOutput:
            if inject_workdir:       # the run's project folder, else the default working folder
                from .terminal import workdir
                a = {**a, "workdir": str(workdir(ctx.settings, ctx.workdir))}
            try:
                res = await asyncio.wait_for(session.call_tool(tool_name, a), CALL_TIMEOUT)
            except asyncio.TimeoutError:
                raise ActionError("MCP tool timed out.") from None
            parts = []
            for c in res.content:
                text = getattr(c, "text", None)
                parts.append(text if text is not None else f"[{getattr(c, 'type', 'content')} omitted]")
            body = _truncate("\n".join(parts) or "(empty result)", ctx.settings.max_read_tokens)
            return ToolOutput(_wrap("mcp_result", body), ok=not res.is_error)
        return handler
