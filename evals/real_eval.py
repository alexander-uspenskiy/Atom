"""Real-data A/B eval: replay AtomHealth meal-photo analyses and run the scheduled agents live (read-only).

Usage (one model server up at a time; the eval talks to the profile's port):
  uv run python -m evals.real_eval build                       # extract the food testset from run history
  uv run python -m evals.real_eval foods  --profile uncensored [--repeat 1] [--limit N]
  uv run python -m evals.real_eval agents --profile uncensored [--only whatsapp portal dv]
  uv run python -m evals.real_eval compare A.json B.json       # side-by-side table of two food result files

Food cases replay the exact stored task text + uploaded photos of past AtomHealth runs (data/atom.db, data/uploads).
Reference = what the production model answered then. Scheduled agents run with Telegram-sending and memory-writing
tools removed, so an A/B run never messages you or pollutes memory. Testset and results stay under data/evals_real/
(git-ignored, personal data).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sqlite3
import statistics
import time
from pathlib import Path

from atom.config import LLM_PROFILES, get_settings, profile_target
from atom.services import Services

_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]")
MEAL_AGENT = "AtomHealth"
SCHEDULES = {"portal": "Portal checker", "whatsapp": "WhatsApp checker", "dv": "DV lottery checker"}
BLOCKED_TOOLS = ("telegram", "remember")           # no outbound messages / memory writes during an A/B run


def _out_dir(settings) -> Path:
    d = Path(settings.data_dir) / "evals_real"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _json_of(text) -> dict | None:
    if not isinstance(text, str):
        return text if isinstance(text, dict) else None
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        return None


def _totals(j: dict | None) -> tuple[float | None, float | None]:
    try:
        items = j["items"]
        return sum(float(i["grams"]) for i in items), sum(float(i["kcal"]) for i in items)
    except Exception:  # noqa: BLE001
        return None, None


def _kcal_consistent(j: dict | None) -> bool | None:
    try:
        for i in j["items"]:
            calc = 4 * float(i["protein_g"]) + 4 * float(i["carbs_g"]) + 9 * float(i["fat_g"])
            if abs(calc - float(i["kcal"])) > max(25, 0.2 * calc):
                return False
        return True if j["items"] else None
    except Exception:  # noqa: BLE001
        return None


def _scale_used(notes: str | None) -> bool:
    n = (notes or "").lower()
    return "scale" in n and not re.search(r"no (visible |readable )?(food )?scale|without a scale|scale (is )?(not|n't)|not visible", n)


def _truth_grams(caption: str) -> float | None:
    """Total weight stated by the user in the caption ('Total weight is 305g', 'weight is 445g')."""
    m = re.search(r"(?:total )?weight is (\d+)\s*g", caption, re.I)
    return float(m.group(1)) if m else None


# ---------------------------------------------------------------- build
def build(settings) -> Path:
    db = sqlite3.connect(Path(settings.data_dir) / "atom.db")
    aid = db.execute("select id from agents where name=?", (MEAL_AGENT,)).fetchone()[0]
    cases: dict[tuple, dict] = {}
    for rid, task, cfg, res, st in db.execute(
            "select id, task, config_json, result_json, status from runs where agent_id=? "
            "and task like 'You are a careful nutrition%' and status='done' order by started_at", (aid,)):
        imgs = tuple(json.loads(cfg).get("images") or [])
        cap = re.search(r"User caption: (.*)$", task, re.S)
        cap = cap.group(1).strip() if cap else ""
        key = (imgs, cap)
        ref = _json_of(json.loads(res)) if res else None
        if not imgs or key in cases or ref is None:
            continue                      # first successful run per (photos, caption) is the reference
        g, k = _totals(ref)
        cases[key] = {"id": f"f{len(cases) + 1:02d}", "images": list(imgs), "caption": cap, "task": task,
                      "ref_run": rid, "ref_is_food": ref.get("is_food"), "ref_grams": g, "ref_kcal": k,
                      "ref_notes": ref.get("notes", ""), "ref_scale": _scale_used(ref.get("notes")),
                      "truth_grams": _truth_grams(cap)}
    out = _out_dir(settings) / "foods.json"
    out.write_text(json.dumps(list(cases.values()), indent=1, ensure_ascii=False))
    n_scale = sum(c["ref_scale"] for c in cases.values())
    n_truth = sum(c["truth_grams"] is not None for c in cases.values())
    n_nofood = sum(c["ref_is_food"] is False for c in cases.values())
    print(f"{len(cases)} food cases -> {out}  (scale-read: {n_scale}, user-stated total weight: {n_truth}, "
          f"not-food: {n_nofood})")
    return out


# ---------------------------------------------------------------- runner helpers
async def _start(profile: str | None) -> Services:
    settings = get_settings()
    if profile:
        url, alias = profile_target(profile)
        settings = settings.model_copy(update={"llm_profile": profile, "llm_base_url": url, "llm_model": alias})
    svc = Services(settings)
    if profile:      # Services reads the DB-stored settings, which override the copy above: pin the profile explicitly
        eff = svc.settings.effective().model_copy(update={"llm_profile": profile, "llm_base_url": url, "llm_model": alias})
        svc.llm.reconfigure(eff)
        svc.agent_runner.update_settings(eff)
    print(f"model profile: {profile or settings.llm_profile} ({svc.llm.target(None)[1]} @ {svc.llm.target(None)[0]})")
    if not await svc.llm.healthy():
        raise SystemExit(f"LLM server not reachable. Start it: ops/llama-server.sh {settings.llm_profile}")
    svc.connectors.attach = lambda s: None          # do not start Telegram polling (the live server owns the bot)
    await svc.startup(scheduler=False)
    return svc


def _agent(svc: Services, name: str) -> dict:
    return next(a for a in svc.agents.list() if a["name"] == name)


async def _run(svc: Services, agent: dict, task: str, *, images=None, start_url=None, max_steps=None,
               allowed_domains=None, thinking=None, effort=None):
    rm = svc.run_manager
    ov = {k: v for k, v in (("max_steps", max_steps), ("thinking", thinking), ("effort", effort)) if v}
    cfg = rm.resolve(agent, start_url=start_url, overrides=ov or None, trigger="api")
    cfg.images = list(images or [])
    if allowed_domains is not None:
        cfg.allowed_domains = allowed_domains or None
    names = cfg.tool_names if cfg.tool_names is not None else list(svc.tool_names)   # None = every tool
    cfg.tool_names = [t for t in names if not any(b in t for b in BLOCKED_TOOLS)]
    row = rm._create_row(task, cfg)
    return await rm._execute(row["id"], None)


def _stats(res) -> dict:
    return {"run_id": res.run_id, "status": res.status, "steps": res.steps, "wall_s": round(res.wall_seconds, 1),
            "llm_s": round(res.llm_seconds, 1), "prompt_tokens": res.prompt_tokens,
            "processed_tokens": res.processed_tokens, "completion_tokens": res.completion_tokens,
            "decode_tps": round(res.completion_tokens / res.llm_seconds, 1) if res.llm_seconds else None}


def _text(res) -> str:
    r = res.result
    return r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)


# ---------------------------------------------------------------- foods
async def foods(a) -> int:
    settings = get_settings()
    path = _out_dir(settings) / "foods.json"
    if not path.exists():
        build(settings)
    cases = json.loads(path.read_text())
    if a.limit:
        cases = cases[:a.limit]
    svc = await _start(a.profile)
    agent = _agent(svc, MEAL_AGENT)
    if a.instructions:       # variant instructions for this run only (the stored agent is not modified)
        agent = {**agent, "instructions": Path(a.instructions).read_text()}
    state0 = svc.agents.get_state(agent["id"])["text"]
    rows = []
    for rep in range(a.repeat):
        for c in cases:
            svc.agents.set_state(agent["id"], "")        # every case starts without the previous meal's saved state
            res = await _run(svc, agent, c["task"], images=c["images"], max_steps=agent.get("max_steps"),
                             thinking=a.thinking, effort=a.effort)
            txt = _text(res)
            j = _json_of(txt) if res.status == "done" else None
            g, k = _totals(j)
            row = {"case": c["id"], "rep": rep, "caption": c["caption"], "valid_json": j is not None,
                   "is_food": (j or {}).get("is_food"), "ref_is_food": c["ref_is_food"],
                   "grams": g, "kcal": k, "ref_grams": c["ref_grams"], "ref_kcal": c["ref_kcal"],
                   "kcal_consistent": _kcal_consistent(j), "scale_mentioned": _scale_used((j or {}).get("notes")),
                   "ref_scale": c["ref_scale"], "truth_grams": c["truth_grams"], "cjk": len(_CJK.findall(txt)),
                   "notes": (j or {}).get("notes", "")[:200], "items": [i.get("name") for i in (j or {}).get("items", [])],
                   **_stats(res)}
            rows.append(row)
            print(f"{c['id']} {c['caption'][:30]:30s} {res.status:6s} food={row['is_food']} g={g} (ref {c['ref_grams']}) "
                  f"{res.wall_seconds:.0f}s")
    svc.agents.set_state(agent["id"], state0)
    await svc.shutdown()
    out = _out_dir(settings) / f"foods_{a.profile or settings.llm_profile}{a.tag}_{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    summarize(rows)
    print(f"wrote {out}")
    return 0


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if r["valid_json"]]
    ratio = [r["grams"] / r["ref_grams"] for r in ok if r["grams"] and r["ref_grams"]]
    truth = [abs(r["grams"] - r["truth_grams"]) / r["truth_grams"] for r in ok if r["grams"] and r["truth_grams"]]
    s = {"runs": len(rows), "valid_json": f"{len(ok)}/{len(rows)}",
         "is_food_agrees_with_ref": f"{sum(r['is_food'] == r['ref_is_food'] for r in ok)}/{len(ok)}",
         "kcal_consistent": f"{sum(bool(r['kcal_consistent']) for r in ok)}/{len(ok)}",
         "scale_mention_matches_ref": f"{sum(r['scale_mentioned'] == r['ref_scale'] for r in ok)}/{len(ok)}",
         "grams_vs_ref_median_ratio": round(statistics.median(ratio), 2) if ratio else None,
         "grams_within_25pct_of_ref": f"{sum(0.75 <= x <= 1.25 for x in ratio)}/{len(ratio)}",
         "err_vs_user_stated_weight_median": round(statistics.median(truth), 2) if truth else None,
         "cjk_chars": sum(r["cjk"] for r in rows),
         "median_wall_s": round(statistics.median(r["wall_s"] for r in rows), 1) if rows else None,
         "median_steps": statistics.median(r["steps"] for r in rows) if rows else None,
         "decode_tps_median": statistics.median([r["decode_tps"] for r in rows if r["decode_tps"]] or [0])}
    print("\n=== FOODS SUMMARY ===")
    for k, v in s.items():
        print(f"{k:34s} {v}")
    return s


def compare(a) -> None:
    A, B = (json.loads(Path(p).read_text()) for p in a.files)
    ia = {(r["case"], r["rep"]): r for r in A}
    print(f"{'case':5s} {'caption':28s} {'ref_g':>6s} {'A_g':>6s} {'B_g':>6s} {'A_s':>5s} {'B_s':>5s}  A items | B items")
    for r in B:
        x = ia.get((r["case"], r["rep"]))
        if not x:
            continue
        f = lambda v: "-" if v is None else f"{v:.0f}"  # noqa: E731
        print(f"{r['case']:5s} {r['caption'][:28]:28s} {f(r['ref_grams']):>6s} {f(x['grams']):>6s} {f(r['grams']):>6s} "
              f"{x['wall_s']:5.0f} {r['wall_s']:5.0f}  {', '.join(x['items'])[:40]} | {', '.join(r['items'])[:40]}")
    for name, rows in zip(("A", "B"), (A, B)):
        print(f"\n[{name}]")
        summarize(rows)


# ---------------------------------------------------------------- scheduled agents
async def agents(a) -> int:
    svc = await _start(a.profile)
    db = svc.db
    out = []
    for key in (a.only or list(SCHEDULES)):
        agent = _agent(svc, SCHEDULES[key])
        sch = next(s for s in svc.scheduler.schedules.list() if s["agent_id"] == agent["id"])
        print(f"\n### {key}: {sch['name']}")
        res = await _run(svc, agent, sch["task"], start_url=sch.get("start_url"), images=sch.get("images") or [])
        txt = _text(res)
        row = {"agent": key, "result": txt, "cjk": len(_CJK.findall(txt)), **_stats(res)}
        out.append(row)
        print(f"=> {res.status} steps={res.steps} wall={res.wall_seconds:.0f}s\n{txt[:600]}")
    await svc.shutdown()
    path = _out_dir(get_settings()) / f"agents_{a.profile or get_settings().llm_profile}_{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"\nwrote {path}")
    return 0


def main() -> None:
    p = argparse.ArgumentParser()
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("build")
    for n in ("foods", "agents"):
        q = sp.add_parser(n)
        q.add_argument("--profile", choices=list(LLM_PROFILES))
        if n == "foods":
            q.add_argument("--repeat", type=int, default=1)
            q.add_argument("--limit", type=int, default=0)
            q.add_argument("--instructions", help="file with replacement agent instructions for this run")
            q.add_argument("--thinking", choices=["off", "auto", "on"])
            q.add_argument("--effort", choices=["low", "medium", "high", "xhigh"])
            q.add_argument("--tag", default="", help="suffix for the result file name")
        else:
            q.add_argument("--only", nargs="*", choices=list(SCHEDULES))
    c = sp.add_parser("compare")
    c.add_argument("files", nargs=2)
    a = p.parse_args()
    if a.cmd == "build":
        build(get_settings())
    elif a.cmd == "compare":
        compare(a)
    else:
        raise SystemExit(asyncio.run({"foods": foods, "agents": agents}[a.cmd](a)))


if __name__ == "__main__":
    main()
