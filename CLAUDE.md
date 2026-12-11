# Atom

Local AI agent: a Playwright-driven browser agent on a local llama.cpp model (Qwen / Arete 27B), with scheduler, chat assistant, Telegram/Gmail connectors, MCP, skills/memory and a React dashboard. [README.md](README.md) is the feature and usage reference; `docs/` holds API and design docs.

## Commands

```sh
ops/start.sh                                   # llama-server (:8080) + dashboard backend (:8787)
uv run python -m atom serve                    # backend only
uv run python -m atom run "task" --url <url>   # one-off agent run (also: runs, show <id>, llm-check)
uv run pytest                                  # tests; no model needed (scripted fake LLM + local fixture site)
uv run pytest tests/test_x.py::test_name       # single test
uv run python -m evals.run_evals --suite all   # model evals
cd web && pnpm install && pnpm dev             # frontend dev (proxies /api to :8787)
cd web && pnpm build                           # tsc --noEmit + vite build -> web/dist
```

## Architecture

- Python 3.13 package `atom/`: `agent.py` (browser agent loop), `llm.py`/`models.py`/`config.py` (`LLM_PROFILES`, one llama-server per profile), `assistant.py` (chat), `scheduler.py` (APScheduler), `runs.py`/`db.py`/`stores.py` (persistence), `tools.py`, `skills.py`, `mcp.py`, `terminal.py`, `variables.py` (secrets/`{{NAME}}`), `actions.py` (approval-gated persistent changes).
- Subpackages: `atom/browser/` (Playwright session, snapshot, reader), `atom/connectors/` (subclass `Connector`; Gmail, Telegram, OAuth), `atom/server/app.py` (FastAPI app, `VERSION`, serves `web/dist`).
- Frontend `web/` is React + Vite + TS (pnpm); the backend serves the built bundle, so rebuild after UI changes.

# Atom project rules

- **Always bump the build version** with every change that is committed. Keep these two in sync:
  `VERSION` in `atom/server/app.py` (shown in the UI sidebar as `vX.Y.Z`) and `"version"` in `web/package.json`.
  Patch (Z) for fixes, minor (Y) for features.
- **Record what each version supports** in `docs/VERSIONS.md` (newest first), so "which version has X?" is answerable.
- Then: rebuild the web UI (`cd web && pnpm build`), commit, push, and restart the server (`python -m atom serve`).
