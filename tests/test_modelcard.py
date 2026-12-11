"""Model cards: GGUF header reader, KV-cache sizing and context planning. Uses tiny synthetic GGUF files."""
from __future__ import annotations

import struct

import pytest

from atom import modelcard as mc

GIB = 1024 ** 3


def _s(x: str) -> bytes:
    b = x.encode()
    return struct.pack("<Q", len(b)) + b


def write_gguf(path, arch="qwen35", **kv) -> None:
    items = {"general.architecture": arch, **{f"{arch}.{k}": v for k, v in kv.items()}}
    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(items) + 1)
    for k, v in items.items():
        out += _s(k)
        if isinstance(v, str):
            out += struct.pack("<I", 8) + _s(v)
        elif isinstance(v, list):
            out += struct.pack("<I", 9) + struct.pack("<IQ", 4, len(v)) + b"".join(struct.pack("<I", x) for x in v)
        else:
            out += struct.pack("<I", 4) + struct.pack("<I", v)
    out += _s("tokenizer.ggml.tokens") + struct.pack("<I", 9) + struct.pack("<IQ", 8, 3) + _s("a") + _s("bb") + _s("c")
    path.write_bytes(out + b"\0" * 1000)


HYBRID = {"block_count": 40, "context_length": 262144, "embedding_length": 2048,
          "attention.head_count": 16, "attention.head_count_kv": 2, "attention.key_length": 256,
          "attention.value_length": 256, "full_attention_interval": 4}


def test_reads_header_and_skips_tokenizer(tmp_path):
    f = tmp_path / "m.gguf"
    write_gguf(f, **HYBRID)
    meta = mc.read_gguf_meta(f)
    assert meta["qwen35.context_length"] == 262144
    assert meta["tokenizer.ggml.tokens"] == 3


def test_hybrid_model_counts_only_full_attention_layers(tmp_path):
    f = tmp_path / "m.gguf"
    write_gguf(f, **HYBRID)
    facts = mc.inspect_gguf(f)
    assert facts["full_attention_layers"] == 10
    # K and V: 2 heads x (256 + 256) x 2 bytes x 10 layers
    assert mc.kv_bytes_per_token(facts, "f16") == 2 * 512 * 2 * 10
    assert mc.kv_bytes_per_token(facts, "q8_0") < mc.kv_bytes_per_token(facts, "f16")


def test_plain_transformer_uses_all_layers_and_derives_head_size(tmp_path):
    f = tmp_path / "m.gguf"
    write_gguf(f, arch="llama", block_count=32, context_length=8192, embedding_length=4096,
               **{"attention.head_count": 32, "attention.head_count_kv": 8})
    facts = mc.inspect_gguf(f)
    assert facts["full_attention_layers"] == 32 and facts["key_length"] == 128


def test_per_layer_kv_heads_array(tmp_path):
    f = tmp_path / "m.gguf"
    write_gguf(f, block_count=4, context_length=4096, embedding_length=512,
               **{"attention.head_count": 8, "attention.head_count_kv": [0, 2, 0, 2], "attention.key_length": 64})
    facts = mc.inspect_gguf(f)
    assert facts["full_attention_layers"] == 2 and facts["kv_heads"] == 2


def test_rejects_non_gguf_and_incomplete(tmp_path):
    bad = tmp_path / "bad.gguf"
    bad.write_bytes(b"nope" * 10)
    with pytest.raises(mc.ModelCardError):
        mc.read_gguf_meta(bad)
    f = tmp_path / "m.gguf"
    write_gguf(f, block_count=4)
    with pytest.raises(mc.ModelCardError):
        mc.inspect_gguf(f)


def test_shards_are_summed(tmp_path):
    a, b = tmp_path / "x-00001-of-00002.gguf", tmp_path / "x-00002-of-00002.gguf"
    write_gguf(a, **HYBRID)
    b.write_bytes(b"\0" * 5000)
    facts = mc.inspect_gguf(a)
    assert facts["files_found"] == 2 and facts["weights_bytes"] == a.stat().st_size + 5000


def facts(**kw):
    base = {"ctx_train": 262144, "weights_bytes": 20 * GIB, "kv_heads": 2, "key_length": 256, "value_length": 256,
            "full_attention_layers": 10}
    return {**base, **kw}


def test_plan_fits_budget_and_caps():
    plan = mc.plan_context(facts(), kv_type="q8_0", slots=3, ram_bytes=64 * GIB)
    assert plan["ctx_total"] % (3 * mc.CTX_STEP) == 0
    assert plan["ctx_per_slot"] <= 262144 and plan["ctx_total"] <= mc.DEFAULT_PRACTICAL_CAP
    assert plan["est_kv_bytes"] <= plan["budget_bytes"] and not plan["warnings"]


def test_plan_is_limited_by_memory():
    plan = mc.plan_context(facts(weights_bytes=50 * GIB), kv_type="f16", slots=1, ram_bytes=64 * GIB,
                           practical_cap=10**7)
    assert plan["est_kv_bytes"] <= 2 * GIB + 1


def test_plan_warns_when_forced_too_large():
    plan = mc.plan_context(facts(), kv_type="f16", slots=1, ram_bytes=24 * GIB, ctx_total=900000)
    assert any("exceeds the trained context" in w for w in plan["warnings"])
    assert any("does not fit" in w for w in plan["warnings"])


def test_card_roundtrip_and_validation(tmp_path):
    f = tmp_path / "m.gguf"
    write_gguf(f, **HYBRID)
    card = mc.build_card("test-model", f, alias="tm", port=9000, ram_bytes=64 * GIB)
    assert card["ctx_total"] == card["ctx_per_slot"] * card["slots"]
    mc.save_card(card, tmp_path / "cards")
    assert mc.load_cards(tmp_path / "cards")["test-model"]["alias"] == "tm"
    assert "test-model" in mc.describe(card)
    with pytest.raises(mc.ModelCardError):
        mc.validate_card(dict(card, id="Bad Id"))
    with pytest.raises(mc.ModelCardError):
        mc.validate_card(dict(card, ctx_total=card["ctx_total"] + 1))
    with pytest.raises(mc.ModelCardError):
        mc.validate_card(dict(card, kv_type="q2"))
