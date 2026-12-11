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
