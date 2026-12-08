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
Round-1 verdict: keep Qwen3.8 as default (superseded by round 2 below: Qwen4 with tuned instructions was deployed as the active model in 0.23.0).

## Harness notes
- `--profile` was silently overridden by the DB-stored llm_profile; fixed in `run_evals.py` and `real_eval.py`.
- Telegram polling is disabled in `real_eval.py`; `run_evals.py` still starts it (conflicts with the live bot).

## Round 2: Qwen4 with tuned instructions + thinking on, effort xhigh (76 food cases)
Instructions: `evals/prompts/atomhealth_qwen4.md` (food check first, no reuse of saved state, max 3 zooms, portion sanity
ranges, plate subtraction, short valid JSON). Run: `real_eval foods --profile qwen4u --instructions ... --thinking on
--effort xhigh`; saved agent state is cleared before every case.

| | Qwen3.8 | Qwen4 v1 (old instr., thinking off) | Qwen4 v2 (new instr., xhigh) |
|---|---|---|---|
| valid JSON | 75/76 | 74/76 | 76/76 |
| is_food agrees with reference | 72/75 | 67/74 | 73/76 |
| blank images reported as food (of 8) | 0 | 7 | 0 |
| kcal consistent with macros | 54/75 | 62/74 | 63/76 |
| grams within 25% of reference | 54/64 | 48/66 | 50/65 |
| median / p90 wall | 75 / 126 s | 21.5 / 45 s | 54.8 / 144 s |
| median decode tok/s | 4.8 | 22.9 | 35 |
| max steps in one case | 6 | 49 | 24 |

Outliers fixed: chicken soup 1500 g -> 370 g (ref 450), tuna rice salad 1892 g -> 272 g (ref 572), oats 645 g -> 289 g.
Still weak: portion accuracy vs the reference (50/65 within 25%, vs 54/64) and one 24-step case (`f44`).
Thinking at xhigh costs ~2.5x the wall time of Qwen4 v1 but is still ~1.4x faster than Qwen3.8 at median (p90 about equal).
