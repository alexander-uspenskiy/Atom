# Running the model server as a service (macOS)

`ops/start.sh` and Atom's model picker start a llama-server for as long as you leave them running. After a reboot
nothing comes back by itself, so chat, Telegram, scheduled runs and AtomHealth have no model until you start one.
`ops/llm-service.sh` runs a profile's llama-server as a **launchd agent** instead: it starts at login and restarts
if it dies.

## Commands

```sh
ops/llm-service.sh install qwen4u     # write ~/Library/LaunchAgents/local.atom.llm-qwen4u.plist and load it
ops/llm-service.sh status             # every profile: port answers?, plist present?, launchd loaded?
ops/llm-service.sh status qwen4u
ops/llm-service.sh print qwen4u       # show the plist without installing it
ops/llm-service.sh disable uncensored # unload it and stop it starting at login (plist kept)
ops/llm-service.sh enable uncensored  # undo disable (loads it again if the plist exists)
ops/llm-service.sh uninstall qwen4u   # unload and delete the plist (model files stay)
```

Profiles are `qwen` (:8080), `arete` (:8081), `uncensored` (:8082) and `qwen4u` (:8083), as in `LLM_PROFILES`
(`atom/config.py`). The launched command is `ops/llama-server.sh <profile>`, so every flag, including the prompt cache
cap, comes from that one script. Output goes to `logs/llama-server-<profile>.log`, the same file Atom's model picker uses.

## Install only the profile you use

Each running profile holds its whole model in memory (about 18 GB for Qwen3.8, 36 GB for Qwen4). Two at once on a
64 GB Mac pushed it into swap. If an old job for another profile is still installed, disable it:

```sh
ops/llm-service.sh disable uncensored
ops/llm-service.sh install qwen4u
```

## Things to know

- **Stop does not stick.** `KeepAlive` restarts the server about 10 s after it exits, so the model picker's Stop button
  (and `kill`) only restart it. To stop it for good, `ops/llm-service.sh disable <profile>` (or `uninstall`).
- **Switching models.** Make the new profile the default in the picker, then `disable` the old one and `install` the new
  one. Atom adopts a server it did not start, by looking at the profile's port.
- **Restarting after a change** to `ops/llama-server.sh` or its environment: `launchctl kickstart -k gui/$(id -u)/local.atom.llm-<profile>`.
- **Prompt cache.** `llama-server.sh` passes `--cache-ram 3072` (MiB; llama.cpp's own default is 8192). Override with
  `ATOM_CACHE_RAM`. To make launchd pass a variable, add it to the plist's `EnvironmentVariables`. Raise it if
  `removing oldest entry` lines keep appearing in the log while the machine is not swapping.
- **Qwen4 needs the llama.cpp master build** (`LLAMA_SERVER_BIN`, default `~/src/llama.cpp-master/build/bin/llama-server`).
  launchd runs with a minimal `PATH`; the script and plist set the paths they need.
- **Diagnosing:** `launchctl print gui/$(id -u)/local.atom.llm-qwen4u` shows the state and last exit code;
  `launchctl print-disabled gui/$(id -u) | grep llm` shows what is disabled.
- **The Atom backend and image services** run as their own launchd jobs (`local.atom.serve`, `local.atom.image-*`).
  Restart the backend with `launchctl kickstart -k gui/$(id -u)/local.atom.serve`.

## Context window comes from the model card

How many tokens a slot can hold is a property of the model and of the machine's memory, not a constant, so it lives in
a **model card** (`modelcards/<profile>.json`, built by `atom/modelcard.py`) instead of in the launcher:

- On every start `ops/llama-server.sh` runs `atom models <profile> --shell` and uses the card's `ctx_total`, `slots`
  and `kv_type` for `-c`, `-np` and `--cache-type-k/v`. A missing card is created from the GGUF header (trained
  context, full-attention layers, KV heads, file size) with the largest total context that fits RAM minus 12 GiB of
  headroom, capped at 512k and at the trained context per slot. A card is rebuilt automatically when the model file
  changes, and left alone otherwise, so you can edit `slots`, `kv_type` or `ctx_total` in the JSON (keep
  `ctx_total = ctx_per_slot x slots`). If the card cannot be made the old defaults apply (98304 total, 3 slots).
- Env overrides for one run: `ATOM_CTX_TOTAL`, `ATOM_SLOTS`, `ATOM_KV_TYPE`.
- Atom compares the running server with the card on every status poll. `GET /api/llm/context` (and `llm.context` in
  `/api/status`) report `ok` or `mismatch`, and a mismatch is logged. `POST /api/models/<profile>/restart` applies a
  changed card (launchd brings the server back with the new sizes). The first start after this change was 32768 per slot;
  Qwen4 now runs 3 x 172,032 with q8_0 KV (about 6 GiB more wired memory than before, no swap).
- `uv run python -m atom models <profile>` prints the card without writing it; `--write` saves it with other options
  (`--slots`, `--kv-type`, `--ctx-total`, `--headroom`, `--cap`).
- Katana asks the same `/slots` endpoint for the window it tells the Claude CLI to use.
- Atom's own compaction threshold for agent runs (`compact_at_tokens`, 20000) is separate and not tied to the card.
