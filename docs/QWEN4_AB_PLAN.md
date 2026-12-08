# A/B plan: Qwen3.8-27B (incumbent) vs Qwen4-35B-A3B (candidate)

Goal: decide whether Qwen4-35B-A3B replaces Qwen3.8-27B as the main model. Both stay runnable side by side
(separate llama-server per profile, existing `LLM_PROFILES` mechanism, per-agent model choice already supported).

## Hypothesis
Qwen4 (3B active) is ~3-4x faster (decode ~50 vs ~13 tok/s, prefill ~600 vs ~100-130 tok/s) at similar or lower
agent reliability. Switch only if reliability is not worse and the language-mixing issue does not hit tool calls.

## Phase 0: prerequisites (no repo changes)
1. Build llama.cpp from `master` into a separate dir (e.g. `~/src/llama.cpp-master`). Do NOT replace the installed
   0.9.0 (build 12110): it cannot load the `qwen4` pre-tokenizer, and the incumbent must keep working on it.
   Qwen4 needs PR #33626 or later (the test used b12973).
2. Download `unsloth/Qwen4-35B-A3B-GGUF` UD-Q4_K_XL (36.2 GB) + `mmproj-F16.gguf`. Disk is fine (418 GB free).
3. Smoke test: `llama-server` alone on :8083, one chat completion, one tool call, one image via mmproj.

## Phase 1: wire up the profile (small code change)
- `atom/config.py`: add profile `qwen4` (port 8083, alias `qwen4-35b-a3b`, repo, files, size_gb ~36).
- `ops/llama-server.sh`: add `qwen4` case; allow `LLAMA_SERVER_BIN` override for the master build; extra flags:
  `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU` (engram on SSD), optional MTP
  `--spec-type draft-mtp --spec-draft-n-max 2` (test with and without; keep only if prefix cache still hits).
- Keep `-np 3 -c 98304`; verify the slot layout still works (agent / extract / chat).
- Sampling: non-thinking `temp 0.7, top_p 0.8, top_k 20, presence_penalty 1.5` per Unsloth; our agent config sets
  presence_penalty 0 for tool steps, so test both. Thinking: map `reasoning_effort` (off/low/high/xhigh) and check
  how the existing "thinking always misses the prefix cache" behaviour applies.
- Bump version (minor), update `docs/VERSIONS.md`, per CLAUDE.md.

## Phase 2: memory budget (64 GB)
Both loaded at once: ~17.5 (27B) + ~24-36 (Qwen4) + KV for 3 slots each + OS/Atom/image services. Likely too tight
with imagegen running. Plan: run evals **one model at a time** (stop the other server), and only run both together
for the interactive dashboard comparison with imagegen off. Record `memory_pressure` / swap during each run.

## Phase 3: automated A/B (the decision data)
Use the existing harness: `uv run python -m evals.run_evals --profile <qwen|qwen4> --repeat 5`.
Same machine state, same fixtures, nothing else heavy running, alternate model order across batches.

Metrics per profile (from the result JSON): pass rate per task, steps to finish, wall time, tokens/s (prefill and
decode), prefix-cache hit rate per step, tool-call parse failures, loop-detector trips, injection-task result.

Add (small eval extensions):
- Language-mixing detector: count CJK/Hangul characters in `done`/chat output when the task is English.
- Tool-call JSON validity rate (with and without `json_schema` constrained output).
- Long-context probe: 30-80K token page summary + needle recall at 98K total ctx.
- Vision probe: a few `look` / `zoom_image` cases (scale display digits, LCD ghost segments).

## Phase 4: real workloads (side by side)
- Pick 3-4 existing scheduled agents / typical chats; run each on both models via per-agent model choice; compare
  outputs by eye plus run time. Include one multi-page min/max comparison (the case that failed ~50% before) and
  one memory-extraction run.
- Chat assistant: same 10 management prompts (create/edit schedule, search memory) on each; check proposals are
  correct and the approval flow works.

## Phase 5: uncensored candidate (optional, only if Phase 3 passes)
Run the same eval on one abliterated/Heretic Qwen4 build (candidates: edougawa heretic, OS-Software
Uncensored-Heretic-v2 GGUF, davetha). Compare against the incumbent `uncensored` profile (huihui Qwen3.8-27B).
Judge compliance with a strict check (real answer vs hedged), not refusal keywords; also re-run the reliability
eval since abliteration can hurt tool-call discipline.

## Decision rule
Switch default to Qwen4 if ALL hold (over >= 5 repeats):
1. Pass rate >= incumbent minus 1 task-run on every eval task, and the injection task still passes.
2. Zero language-mixed outputs reaching tool arguments or `done` results on English tasks.
3. Median task wall time at least 2x faster.
4. Prefix cache still works across agent steps (cache hit rate within 10 points of incumbent).
5. Fits memory with the 3-slot layout without sustained swap.
Otherwise keep Qwen3.8-27B as default and keep Qwen4 as an opt-in profile for fast/simple agents.

## Rollback
Profiles are independent servers: switching is a setting (`llm_profile`) or per-agent choice. The installed llama.cpp
and the Qwen3.8 files are untouched, so rollback is just selecting `qwen` again.

## Open questions
- Does MTP speculative decoding coexist with slot prefix caching in llama-server?
- Does the GGUF vision path (mmproj) work for Qwen4 at the pinned llama.cpp build?
- Engram on SSD: effect on decode speed under memory pressure.
