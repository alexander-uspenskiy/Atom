#!/usr/bin/env bash
# Start llama-server for Atom. Three slots: 0 = agent loop (kept warm), 1 = extraction / escalated thinking,
# 2 = dashboard chat. Separate slots mean one workload never evicts another's cached prefix.
set -euo pipefail

# Usage: ops/llama-server.sh [qwen|arete|uncensored|qwen4u]   (default qwen; arete = :8081, uncensored = :8082, qwen4u = Qwen4-35B-A3B Heretic on :8083)
PROFILE="${1:-${ATOM_PROFILE:-qwen}}"
case "$PROFILE" in
  qwen)  DEF_GGUF="$(ls "$HOME"/.cache/huggingface/hub/models--unsloth--Qwen3.8-27B-GGUF/snapshots/*/Qwen3.8-27B-UD-Q4_K_M.gguf | head -1)"
         DEF_PORT=8080; ALIAS=qwen3.8-27b ;;
  arete) DEF_GGUF="$(ls "$HOME"/.cache/huggingface/hub/models--bartowski--NousResearch_Arete-27B-GGUF/snapshots/*/NousResearch_Arete-27B-Q4_K_M.gguf | head -1)"
         DEF_PORT=8081; ALIAS=arete-27b ;;
  uncensored) DEF_GGUF="$(ls "$HOME"/.cache/huggingface/hub/models--huihui-ai--Huihui-Qwen3.8-27B-abliterated-GGUF/snapshots/*/Huihui-Qwen3.8-27B-abliterated-Q4_K.gguf | head -1)"
         DEF_PORT=8082; ALIAS=qwen3.8-27b-uncensored ;;
  qwen4u) DEF_GGUF="$(ls "$HOME"/.cache/huggingface/hub/models--OS-Software--Qwen4-35B-A3B-Uncensored-Heretic-v2-GGUF/snapshots/*/Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-Q4_K_XL-00001-of-00002.gguf | head -1)"
         DEF_PORT=8083; ALIAS=qwen4-35b-a3b-uncensored
         # Qwen4 needs a llama.cpp master build (installed 0.9.0 / b12110 lacks the qwen4 pre-tokenizer).
         LLAMA_SERVER_BIN="${LLAMA_SERVER_BIN:-$HOME/src/llama.cpp-master/build/bin/llama-server}"
         MMPROJ="${ATOM_MMPROJ:-$(dirname "$DEF_GGUF")/mmproj-Qwen4-35B-A3B-BF16.gguf}"
         # Engram (per-layer token embeddings) stays on SSD via mmap + lazy reads; saves RAM for the 3 slots.
         ATOM_EXTRA_ARGS="--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU ${ATOM_EXTRA_ARGS:-}" ;;
  *) echo "unknown profile: $PROFILE (qwen|arete|uncensored|qwen4u)" >&2; exit 2 ;;
esac
MODEL="${ATOM_GGUF:-$DEF_GGUF}"
# Vision projector (OCR / image understanding). Defaults to the mmproj next to the model; set ATOM_MMPROJ=none to disable.
MMPROJ="${MMPROJ:-${ATOM_MMPROJ:-$(dirname "$MODEL")/mmproj-F16.gguf}}"
[ -f "$MMPROJ" ] || MMPROJ="$(dirname "$MODEL")/mmproj-NousResearch_Arete-27B-f16.gguf"
[ -f "$MMPROJ" ] || MMPROJ="$(dirname "$MODEL")/mmproj-model-bf16.gguf"
MMPROJ_ARGS=()
if [ "$MMPROJ" != "none" ] && [ -f "$MMPROJ" ]; then MMPROJ_ARGS=(--mmproj "$MMPROJ"); fi
PORT="${ATOM_LLM_PORT:-$DEF_PORT}"
CTX_TOTAL="${ATOM_CTX_TOTAL:-98304}"   # divided across slots -> 32768 each

# Extra per-run flags, e.g. ATOM_EXTRA_ARGS="--spec-type draft-mtp --spec-draft-n-max 2" (word-split on purpose).
# shellcheck disable=SC2086
# Host-RAM prompt cache (llama-server defaults to 8192 MiB, ~15 saved prefixes of 450-680 MiB). On a 64 GB Mac that
# default pushed the machine into swap, so it is capped; raise ATOM_CACHE_RAM if prefix re-processing becomes the bottleneck.
CACHE_RAM="${ATOM_CACHE_RAM:-3072}"

exec "${LLAMA_SERVER_BIN:-llama-server}" --cache-ram "$CACHE_RAM" ${ATOM_EXTRA_ARGS:-} -m "$MODEL" --jinja \
  -c "$CTX_TOTAL" -np 3 -ngl 99 ${MMPROJ_ARGS[@]+"${MMPROJ_ARGS[@]}"} \
  --host 127.0.0.1 --port "$PORT" \
  --alias "$ALIAS"
