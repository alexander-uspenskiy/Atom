"""Model cards: what a GGUF model can do (trained context, KV-cache cost) and how Atom runs it (slots, total context).

A card is a small JSON file in `modelcards/<id>.json`. `inspect_gguf` reads the facts out of the GGUF header, and
`build_card` turns them plus a memory budget into a card. Nothing here starts a server: the launcher and the
dashboard read the cards.

Memory model (estimates; load the model once to confirm):
  weights      = size of the GGUF file(s)
  KV per token = 2 (K and V) x full-attention layers x KV heads x head size x bytes per element
Models with state-space layers (Qwen3.5-style hybrids, `full_attention_interval`) only cache K/V on every Nth
layer, so they cost far less per token than a plain transformer. The small recurrent state per slot is covered
by the headroom.
"""
from __future__ import annotations

import glob
import json
import os
import re
import struct
import subprocess
from pathlib import Path

CARDS_DIR = Path(__file__).resolve().parent.parent / "modelcards"
HF_CACHE = Path(os.environ.get("HF_HOME", Path.home() / ".cache/huggingface")) / "hub"
GIB = 1024 ** 3

# Bytes per KV element for llama-server's --cache-type-k/v.
KV_TYPES = {"f16": 2.0, "q8_0": 34 / 32, "q4_0": 18 / 32}

DEFAULT_HEADROOM_GIB = 12      # macOS, the Atom server, browsers, image services, Katana
DEFAULT_PRACTICAL_CAP = 524288  # prefill is slow on this hardware, so a larger window is rarely worth it
CTX_STEP = 4096

_SCALAR = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}


class ModelCardError(ValueError):
    pass


# ---------------------------------------------------------------- GGUF header

def _scalar(f, t: int):
    fmt = _SCALAR[t]
    return struct.unpack(fmt, f.read(struct.calcsize(fmt)))[0]


def _string(f) -> str:
    (n,) = struct.unpack("<Q", f.read(8))
    return f.read(n).decode("utf-8", "replace")


def read_gguf_meta(path: str | Path) -> dict:
    """The key/value metadata of a GGUF file. Long arrays (the tokenizer) are replaced by their length,
    short numeric arrays (per-layer KV heads) are kept. Only the header is read, never the tensors."""
    with open(path, "rb") as f:
        if f.read(4) != b"GGUF":
            raise ModelCardError(f"{path} is not a GGUF file")
        (version,) = struct.unpack("<I", f.read(4))
        if version < 2:
            raise ModelCardError(f"unsupported GGUF version {version}")
        _tensors, kv = struct.unpack("<QQ", f.read(16))
        meta: dict = {}
        for _ in range(kv):
            key = _string(f)
            (t,) = struct.unpack("<I", f.read(4))
            if t == 8:
                meta[key] = _string(f)
            elif t == 9:
                et, n = struct.unpack("<IQ", f.read(12))
                if et == 8:                         # strings: must be walked to skip
                    for _i in range(n):
                        f.seek(struct.unpack("<Q", f.read(8))[0], 1)
                    meta[key] = n
                elif n <= 4096:
                    meta[key] = [_scalar(f, et) for _i in range(n)]
                else:
                    f.seek(n * struct.calcsize(_SCALAR[et]), 1)
                    meta[key] = n
            elif t in _SCALAR:
                meta[key] = _scalar(f, t)
            else:
                raise ModelCardError(f"unknown GGUF value type {t} for {key}")
        return meta


def shard_paths(first: str | Path) -> list[Path]:
    """All files of a model: `x-00001-of-00003.gguf` expands to its three shards, a single file to itself."""
    first = Path(first)
    m = re.match(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", first.name)
    if not m:
        return [first]
    total = int(m.group(3))
    return [first.with_name(f"{m.group(1)}-{i:05d}-of-{m.group(3)}.gguf") for i in range(1, total + 1)]


def inspect_gguf(path: str | Path) -> dict:
    """Facts about a model from its GGUF header: architecture, trained context, layers, KV geometry, size."""
    path = Path(path)
    meta = read_gguf_meta(path)
    arch = meta.get("general.architecture")
    if not arch:
        raise ModelCardError("GGUF has no general.architecture")
    get = lambda name, default=None: meta.get(f"{arch}.{name}", default)
    blocks, ctx_train = get("block_count"), get("context_length")
    if not blocks or not ctx_train:
        raise ModelCardError(f"GGUF ({arch}) lacks block_count or context_length")
    heads = get("attention.head_count")
    kv_heads = get("attention.head_count_kv", heads)
    interval = get("full_attention_interval")
    if isinstance(kv_heads, list):                 # per-layer KV heads: layers with 0 have no KV cache
        per_layer = kv_heads
        full_layers = sum(1 for x in per_layer if x)
        kv_heads_eff = (sum(per_layer) / full_layers) if full_layers else 0
    else:
        full_layers = blocks // interval if interval else blocks
        kv_heads_eff = kv_heads
    embd = get("embedding_length")
    key_len = get("attention.key_length") or (embd // heads if embd and heads else None)
    val_len = get("attention.value_length") or key_len
    if not (kv_heads_eff is not None and key_len and val_len):
        raise ModelCardError(f"cannot work out the KV geometry of {arch}")
    sizes = [p.stat().st_size for p in shard_paths(path) if p.exists()]
    return {"architecture": arch, "name": meta.get("general.name"), "ctx_train": int(ctx_train),
            "block_count": int(blocks), "full_attention_layers": int(full_layers),
            "full_attention_interval": interval, "kv_heads": kv_heads_eff, "key_length": int(key_len),
            "value_length": int(val_len), "experts": get("expert_count"), "experts_used": get("expert_used_count"),
            "weights_bytes": sum(sizes), "files_found": len(sizes), "files_expected": len(shard_paths(path))}


def kv_bytes_per_token(facts: dict, kv_type: str = "f16") -> int:
    if kv_type not in KV_TYPES:
        raise ModelCardError(f"kv_type must be one of {', '.join(KV_TYPES)}")
    per_layer = facts["kv_heads"] * (facts["key_length"] + facts["value_length"]) * KV_TYPES[kv_type]
    return int(round(per_layer * facts["full_attention_layers"]))


# ---------------------------------------------------------------- planning

def machine_ram_bytes() -> int:
    try:
        return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def plan_context(facts: dict, *, kv_type: str, slots: int, ram_bytes: int, headroom_gib: float = DEFAULT_HEADROOM_GIB,
                 practical_cap: int = DEFAULT_PRACTICAL_CAP, ctx_total: int | None = None) -> dict:
    """The total context (llama-server `-c`) to run with. Largest value that fits the memory budget, the trained
    context per slot, and the practical cap, unless `ctx_total` is given. Returns the sizing and any warnings."""
    per_token = kv_bytes_per_token(facts, kv_type)
    budget = ram_bytes - facts["weights_bytes"] - int(headroom_gib * GIB)
    fit = max(budget, 0) // per_token if per_token else practical_cap
    ceiling = min(facts["ctx_train"] * slots, practical_cap, fit)
    wanted = ctx_total if ctx_total else ceiling
    total = max(slots * CTX_STEP, wanted // (slots * CTX_STEP) * (slots * CTX_STEP))
    warnings = []
    if budget <= 0:
        warnings.append("The weights alone leave no room in the memory budget.")
    if total // slots > facts["ctx_train"]:
        warnings.append(f"{total // slots} tokens per slot exceeds the trained context ({facts['ctx_train']}).")
    if total * per_token > max(budget, 0):
        warnings.append("The KV cache does not fit the memory budget; the machine may swap.")
    return {"ctx_total": total, "ctx_per_slot": total // slots, "kv_bytes_per_token": per_token,
            "est_kv_bytes": total * per_token, "est_total_bytes": facts["weights_bytes"] + total * per_token,
            "budget_bytes": max(budget, 0), "warnings": warnings}


def build_card(card_id: str, gguf: str | Path, *, label: str | None = None, alias: str | None = None,
               port: int | None = None, repo: str | None = None, mmproj: str | None = None, kv_type: str = "q8_0",
               slots: int = 3, ram_bytes: int | None = None, headroom_gib: float = DEFAULT_HEADROOM_GIB,
               practical_cap: int = DEFAULT_PRACTICAL_CAP, ctx_total: int | None = None) -> dict:
    facts = inspect_gguf(gguf)
    ram = ram_bytes or machine_ram_bytes()
    plan = plan_context(facts, kv_type=kv_type, slots=slots, ram_bytes=ram, headroom_gib=headroom_gib,
                        practical_cap=practical_cap, ctx_total=ctx_total)
    card = {"schema": 1, "id": card_id, "label": label or facts.get("name") or card_id,
            "alias": alias or card_id, "port": port, "repo": repo, "file": Path(gguf).name, "mmproj": mmproj,
            "architecture": facts["architecture"], "ctx_train": facts["ctx_train"],
            "block_count": facts["block_count"], "full_attention_layers": facts["full_attention_layers"],
            "kv_heads": facts["kv_heads"], "key_length": facts["key_length"], "value_length": facts["value_length"],
            "weights_bytes": facts["weights_bytes"], "kv_type": kv_type, "slots": slots,
            "ctx_total": plan["ctx_total"], "ctx_per_slot": plan["ctx_per_slot"],
            "kv_bytes_per_token": plan["kv_bytes_per_token"], "est_kv_bytes": plan["est_kv_bytes"],
            "est_total_bytes": plan["est_total_bytes"],
            "budget": {"ram_bytes": ram, "headroom_gib": headroom_gib, "practical_cap": practical_cap},
            "warnings": plan["warnings"]}
    validate_card(card)
    return card


# ---------------------------------------------------------------- storage

_REQUIRED = {"id": str, "alias": str, "file": str, "architecture": str, "ctx_train": int, "kv_type": str,
             "slots": int, "ctx_total": int, "ctx_per_slot": int, "kv_bytes_per_token": int}


def validate_card(card: dict) -> None:
    if not isinstance(card, dict):
        raise ModelCardError("a model card must be a JSON object")
    for key, typ in _REQUIRED.items():
        if not isinstance(card.get(key), typ) or isinstance(card.get(key), bool):
            raise ModelCardError(f"model card field '{key}' must be a {typ.__name__}")
    if not re.match(r"^[a-z0-9][a-z0-9_-]{0,40}$", card["id"]):
        raise ModelCardError("model card id may only use lowercase letters, digits, - and _")
    if card["kv_type"] not in KV_TYPES:
        raise ModelCardError(f"kv_type must be one of {', '.join(KV_TYPES)}")
    if not 1 <= card["slots"] <= 16:
        raise ModelCardError("slots must be between 1 and 16")
    if card["ctx_total"] != card["ctx_per_slot"] * card["slots"]:
        raise ModelCardError("ctx_total must equal ctx_per_slot x slots")
    if card["ctx_per_slot"] < 2048:
        raise ModelCardError("ctx_per_slot must be at least 2048")


def save_card(card: dict, directory: Path = CARDS_DIR) -> Path:
    validate_card(card)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{card['id']}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(card, indent=2) + "\n")
    tmp.replace(path)
    return path


def load_cards(directory: Path = CARDS_DIR) -> dict[str, dict]:
    cards = {}
    for p in sorted(directory.glob("*.json")):
        card = json.loads(p.read_text())
        validate_card(card)
        cards[card["id"]] = card
    return cards


def find_in_hf_cache(repo: str, filename: str) -> Path | None:
    """The cached file of a Hugging Face repo, newest snapshot first."""
    pattern = str(HF_CACHE / f"models--{repo.replace('/', '--')}" / "snapshots" / "*" / filename)
    hits = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)
    return Path(hits[0]) if hits else None


def describe(card: dict) -> str:
    gib = lambda b: f"{b / GIB:.1f} GiB"
    lines = [f"{card['label']}  ({card['id']}, {card['architecture']})",
             f"  trained context   {card['ctx_train']:,} tokens",
             f"  run with          {card['slots']} slots x {card['ctx_per_slot']:,} = {card['ctx_total']:,} total, KV {card['kv_type']}",
             f"  KV cache          {card['kv_bytes_per_token'] / 1024:.1f} KiB/token -> {gib(card['est_kv_bytes'])}",
             f"  weights           {gib(card['weights_bytes'])}   total estimate {gib(card['est_total_bytes'])}"
             f" of {gib(card['budget']['ram_bytes'])} RAM"]
    lines += [f"  WARNING: {w}" for w in card.get("warnings", [])]
    return "\n".join(lines)


# ---------------------------------------------------------------- profiles, launch, live comparison

_card_cache: dict[str, tuple[float, dict]] = {}


def read_card(card_id: str, directory: Path = CARDS_DIR) -> dict | None:
    """The saved card of a profile, or None. Cached by file mtime, so it is cheap enough for the status poll."""
    path = directory / f"{card_id}.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    hit = _card_cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        card = json.loads(path.read_text())
        validate_card(card)
    except (OSError, ValueError):
        return None
    _card_cache[str(path)] = (mtime, card)
    return card


def ensure_card(profile: str, profiles: dict, directory: Path = CARDS_DIR, **overrides) -> tuple[dict, str]:
    """The card of a model profile, built from its GGUF when there is none or the model file changed (different
    file name, size or trained context). A card whose model is unchanged is kept as it is, so edits to its slots,
    kv_type or ctx_total survive. Returns (card, "kept" | "created" | "rebuilt")."""
    prof = profiles[profile]
    gguf = find_in_hf_cache(prof["repo"], prof["files"][0])
    if not gguf:
        raise ModelCardError(f"{prof['files'][0]} is not in the Hugging Face cache; download the model first")
    facts = inspect_gguf(gguf)
    old = read_card(profile, directory)
    if old and old["file"] == gguf.name and old.get("weights_bytes") == facts["weights_bytes"] \
            and old["ctx_train"] == facts["ctx_train"] and not overrides:
        return old, "kept"
    keep = {k: old[k] for k in ("kv_type", "slots") if old and k in old}
    card = build_card(profile, gguf, label=prof["label"], alias=prof["alias"], port=prof["port"], repo=prof["repo"],
                      mmproj=next((f for f in prof["files"] if f.startswith("mmproj")), None), **{**keep, **overrides})
    save_card(card, directory)
    return card, "rebuilt" if old else "created"


def shell_assignments(card: dict) -> str:
    """Lines for `eval` in ops/llama-server.sh. Only integers and a validated kv_type, so nothing needs quoting."""
    return "\n".join([f"CARD_CTX_TOTAL={card['ctx_total']}", f"CARD_SLOTS={card['slots']}",
                      f"CARD_KV_TYPE={card['kv_type']}"])


def context_report(profile: str, card: dict | None, slots: list[dict], healthy: bool = True) -> dict:
    """What the active model can do (card) next to what the running server was started with (live slots)."""
    sizes = [int(s["n_ctx"]) for s in slots if s.get("n_ctx")]
    live = min(sizes) if sizes else None
    report: dict = {"profile": profile, "card": card, "live": {"slots": slots, "ctx_per_slot": live,
                                                                "slot_count": len(slots)}}
    if card is None:
        report.update(status="no_card", message="No model card yet; it is created the next time the server starts.")
    elif not healthy or live is None:
        report.update(status="down", message="The model server is not answering, so the live window is unknown.")
    elif live == card["ctx_per_slot"] and len(slots) == card["slots"]:
        report.update(status="ok", message=f"Running {len(slots)} slots of {live:,} tokens, as the card says.")
    else:
        report.update(status="mismatch",
                      message=f"The server runs {len(slots)} slots of {live:,} tokens but the card says "
                              f"{card['slots']} of {card['ctx_per_slot']:,}. Restart the model server to apply the card.")
    return report
