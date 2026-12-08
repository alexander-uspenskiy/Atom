# Qwen4-35B-A3B (Heretic-v2 uncensored) vs Qwen3.8-27B (huihui uncensored): real-data A/B, 2026-12-07

Harness: `evals/real_eval.py` (foods = replay of 76 past AtomHealth meal-photo runs; agents = the 3 scheduled agents run
live, read-only, Telegram/remember tools removed). One model server at a time. Result files in `data/evals_real/`.
Candidate = `qwen4u` (llama.cpp master build, `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU`).
Reference for the food cases = what production answered at the time (same model family as the incumbent).

## Speed
| | Qwen3.8 | Qwen4 |
|---|---|---|
| Food median wall | 75 s | 21.5 s |
| Food median decode | 4.8 tok/s | 22.9 tok/s (45 in isolation) |
| Portal agent | 335 s / 45 steps | 99 s / 32 steps |
| WhatsApp agent | 515 s / 14 steps | 158 s / 20 steps |
| DV agent | 218 s / 6 steps | 52 s / 12 steps |

## Food photos (76 cases)
| | Qwen3.8 | Qwen4 |
|---|---|---|
| valid JSON | 75/76 | 74/76 (2 server 500s: invalid tool-call JSON string) |
| is_food agrees with reference | 72/75 | 67/74 |
| kcal consistent with macros | 54/75 | 62/74 |
| grams within 25% of reference | 54/64 | 48/66 |
| CJK chars | 0 | 0 |

Failure mode: 8 history cases are solid-orange blank images. Qwen4 invented a meal on 7 (zoomed into the blank image and
"read" 148 g from a scale, probably anchored on the saved agent state of the previous meal); the incumbent answered
"no food". Qwen4 also produced gross portion outliers (chicken soup 1500 g vs 323 g, tuna rice salad 1892 g vs 450 g).

## Scheduled agents
- DV: equivalent answer (halted by court, same sources).
- Portal: both OK; Qwen3.8 more thorough (documents/expediente, antidoping, extraescolares); Qwen4 faster, shorter.
- WhatsApp: both completed; they disagree on whether the group's Dec 7 6:23 PM message is new (Qwen4 NEW, Qwen3.8 none);
  needs a human check against WhatsApp.
- Needed fix: Qwen4's chat template rejects reasoning_effort "medium" (accepts xhigh|high|low|off); `atom/llm.py` now
  sends "high" for `qwen4*` models.

## Against the decision rule (docs/QWEN4_AB_PLAN.md)
Speed (>= 2x) and zero CJK pass. Reliability does not yet: blank-image hallucination, 2 tool-call JSON failures, wider
portion errors. Prefix-cache and memory checks were not completed (memory: both models together swapped heavily).
Verdict so far: keep Qwen3.8 as default; Qwen4 is a candidate for fast, simple agents (DV-type) only.

## Harness notes
- `--profile` was silently overridden by the DB-stored llm_profile; fixed in `run_evals.py` and `real_eval.py`.
- Telegram polling is disabled in `real_eval.py`; `run_evals.py` still starts it (conflicts with the live bot).
