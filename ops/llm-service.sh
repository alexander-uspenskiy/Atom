#!/usr/bin/env bash
# Run a model profile's llama-server as a launchd agent: starts at login, restarts if it dies.
#
#   ops/llm-service.sh install <profile>     write ~/Library/LaunchAgents/local.atom.llm-<profile>.plist and load it
#   ops/llm-service.sh uninstall <profile>   unload it and delete the plist (the model files stay)
#   ops/llm-service.sh status [<profile>]    show launchd state and whether the port answers
#   ops/llm-service.sh print <profile>       print the plist without installing it
#   ops/llm-service.sh disable <profile>     stop it from starting at login (keeps the plist); enable undoes it
#   ops/llm-service.sh enable <profile>
#
# <profile> is one of qwen | arete | uncensored | qwen4u (see LLM_PROFILES in atom/config.py). Run only the profile
# you actually use: each one holds its whole model in memory. Atom's model picker adopts a server that launchd
# started, but its Stop button is then undone by KeepAlive after ~10 s; use `uninstall` or `disable` to stop it for good.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AGENTS="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"
# (no associative arrays: macOS ships bash 3.2)
port_of() { case "$1" in qwen) echo 8080;; arete) echo 8081;; uncensored) echo 8082;; qwen4u) echo 8083;; *) return 1;; esac; }

die() { echo "error: $*" >&2; exit 2; }
profile_of() { port_of "${1:-}" >/dev/null || die "profile must be one of: qwen arete uncensored qwen4u"; echo "$1"; }
label() { echo "local.atom.llm-$1"; }
plist_path() { echo "$AGENTS/$(label "$1").plist"; }

plist() {
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$(label "$1")</string>
<key>ProgramArguments</key><array>
  <string>/bin/bash</string><string>$ROOT/ops/llama-server.sh</string><string>$1</string>
</array>
<key>WorkingDirectory</key><string>$ROOT</string>
<key>EnvironmentVariables</key><dict>
  <key>PATH</key><string>/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
</dict>
<key>RunAtLoad</key><true/>
<key>KeepAlive</key><true/>
<key>ThrottleInterval</key><integer>10</integer>
<key>StandardOutPath</key><string>$ROOT/logs/llama-server-$1.log</string>
<key>StandardErrorPath</key><string>$ROOT/logs/llama-server-$1.log</string>
</dict></plist>
EOF
}

status_one() {
  local p="$1" port code; port="$(port_of "$1")"
  code=$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/v1/models" || true)
  printf '%-11s port %s  answers=%s  plist=%s  launchd=%s\n' "$p" "$port" "$code" \
    "$([[ -f "$(plist_path "$p")" ]] && echo yes || echo no)" \
    "$(launchctl print "$DOMAIN/$(label "$p")" >/dev/null 2>&1 && echo loaded || echo not-loaded)"
}

cmd="${1:-}"; [[ -n "$cmd" ]] || die "usage: ${0##*/} install|uninstall|status|print|enable|disable <profile>"
case "$cmd" in
  install)
    p="$(profile_of "${2:-}")"; mkdir -p "$AGENTS" "$ROOT/logs"
    plist "$p" > "$(plist_path "$p")"; plutil -lint "$(plist_path "$p")" >/dev/null
    launchctl bootout "$DOMAIN/$(label "$p")" 2>/dev/null || true
    launchctl enable "$DOMAIN/$(label "$p")"
    launchctl bootstrap "$DOMAIN" "$(plist_path "$p")"
    echo "installed $(label "$p"); the model takes a few seconds to a minute to load"; status_one "$p" ;;
  uninstall)
    p="$(profile_of "${2:-}")"
    launchctl bootout "$DOMAIN/$(label "$p")" 2>/dev/null || true
    rm -f "$(plist_path "$p")"; echo "removed $(label "$p")" ;;
  print)   p="$(profile_of "${2:-}")"; plist "$p" ;;
  enable)  p="$(profile_of "${2:-}")"; launchctl enable "$DOMAIN/$(label "$p")"
           [[ -f "$(plist_path "$p")" ]] && launchctl bootstrap "$DOMAIN" "$(plist_path "$p")" 2>/dev/null || true
           status_one "$p" ;;
  disable) p="$(profile_of "${2:-}")"; launchctl bootout "$DOMAIN/$(label "$p")" 2>/dev/null || true
           launchctl disable "$DOMAIN/$(label "$p")"; echo "disabled $(label "$p") (plist kept)" ;;
  status)  if [[ -n "${2:-}" ]]; then status_one "$(profile_of "$2")"; else for p in qwen arete uncensored qwen4u; do status_one "$p"; done; fi ;;
  *) die "unknown command '$cmd'" ;;
esac
