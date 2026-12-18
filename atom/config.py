from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


def _local_tz() -> str:
    try:
        from tzlocal import get_localzone_name
        return get_localzone_name() or "UTC"
    except Exception:  # noqa: BLE001
        return "UTC"


# Model profiles: each runs as its own llama-server (ops/llama-server.sh <profile>) so both can stay loaded.
LLM_PROFILES: dict[str, dict] = {
    "qwen": {"label": "Qwen3.8-27B", "detail": "Unsloth UD-Q4_K_M, 4-bit", "port": 8080, "alias": "qwen3.8-27b",
             "repo": "unsloth/Qwen3.8-27B-GGUF", "files": ["Qwen3.8-27B-UD-Q4_K_M.gguf", "mmproj-F16.gguf"],
             "size_gb": 17.5},
    "arete": {"label": "Arete-27B", "detail": "NousResearch fine-tune of Qwen3.8-27B, Q4_K_M 4-bit", "port": 8081,
              "alias": "arete-27b", "repo": "bartowski/NousResearch_Arete-27B-GGUF",
              "files": ["NousResearch_Arete-27B-Q4_K_M.gguf", "mmproj-NousResearch_Arete-27B-f16.gguf"],
              "size_gb": 18.1},
    "uncensored": {"label": "Qwen3.8-27B Uncensored", "detail": "huihui-ai abliterated Qwen3.8-27B, Q4_K 4-bit",
                   "port": 8082, "alias": "qwen3.8-27b-uncensored", "repo": "huihui-ai/Huihui-Qwen3.8-27B-abliterated-GGUF",
                   "files": ["Huihui-Qwen3.8-27B-abliterated-Q4_K.gguf", "mmproj-model-bf16.gguf"],
                   "size_gb": 17.7},
    "qwen4u": {"label": "Qwen4-35B-A3B Uncensored", "detail": "OS-Software Heretic-v2 abliterated Qwen4-35B-A3B (MoE, 3B active), UD-Q4_K_XL",
               "port": 8083, "alias": "qwen4-35b-a3b-uncensored", "repo": "OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v2-GGUF",
               "files": ["Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-Q4_K_XL-00001-of-00002.gguf",
                         "Qwen4-35B-A3B-Uncensored-Heretic-v2-UD-Q4_K_XL-00002-of-00002.gguf",
                         "mmproj-Qwen4-35B-A3B-BF16.gguf"],
               "size_gb": 37.1},
}


def profile_target(profile: str) -> tuple[str, str]:
    """(base_url, model alias) of a model profile."""
    p = LLM_PROFILES[profile]
    return f"http://127.0.0.1:{p['port']}/v1", p["alias"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ATOM_", env_file=".env", extra="ignore")

    # --- LLM (OpenAI-compatible server, llama-server by default) ---
    llm_profile: str = "qwen"    # qwen | arete | uncensored | qwen4u: picks the server below (see LLM_PROFILES)
    llm_base_url: str = "http://127.0.0.1:8080/v1"
    llm_model: str = "qwen3.8-27b"
    llm_api_key: str = "local"
    agent_slot: int = 0          # llama-server slot kept warm for the agent loop
    extract_slot: int = 1        # separate slot for extraction / escalated thinking
    chat_slot: int = 2           # slot for the dashboard chat assistant
    # Sampling for tool-driving steps (non-thinking). presence_penalty is 0 rather than the model card's
    # 1.5 because a penalty on repeated tokens hurts exact refs / arguments in tool calls.
    temperature: float = 0.6
    top_p: float = 0.8
    top_k: int = 20
    presence_penalty: float = 0.0

    # --- Thinking ---
    agent_thinking: str = "auto"     # off | auto (off, escalate when stuck) | on (always; slow, uses agent slot)
    agent_effort: str = "low"        # low | medium | xhigh
    chat_thinking: bool = False
    chat_effort: str = "low"

    # --- Agent budgets ---
    max_steps: int = 76              # was 38 (+100%)
    max_wall_s: int = 2700           # was 1350 (+100%)
    ctx_per_slot: int = 32768
    chat_max_rounds: int = 24         # model calls (tool rounds) per chat turn before it pauses and asks to continue
    chat_compact_at: float = 0.75    # summarise a chat once it fills this share of its prompt budget
    compact_at_tokens: int = 20000   # compact history once the prompt grows past this
    max_observation_tokens: int = 1500
    max_read_tokens: int = 3000
    max_extract_tokens: int = 4000
    max_tool_calls_per_step: int = 3
    max_concurrent_runs: int = 1

    # --- Browser ---
    headless: bool = True
    live_screenshots: bool = True
    agent_vision: bool = True        # give agents a `look` tool (page screenshot) when the model server has vision
    nav_timeout_ms: int = 30000
    action_timeout_ms: int = 8000
    block_resources: tuple[str, ...] = ("image", "media", "font")
    profile_dir: Path = ROOT / "data" / "profile"

    # --- Terminal (shell access for agents and chat; off by default) ---
    terminal_enabled: bool = False
    terminal_dir: str = ""           # working directory; empty = data/workspace
    terminal_timeout_s: int = 60
    terminal_restrict: bool = True   # guardrail: commands must stay inside the project folder

    # --- Image generation (local Z-Image-Turbo service in ops/imagegen; off by default) ---
    imagegen_enabled: bool = False
    imagegen_url: str = "http://127.0.0.1:8090"
    imagegen_timeout_s: int = 900    # per image; the first one also loads the model (LUSTIFY V10 can take minutes)
    imagegen_max_per_run: int = 5    # cap per agent run / chat turn so a loop cannot burn the GPU
    # Second image service (ops/imagegen-sdxl: CyberRealistic Pony / Illustrious). Chosen per call via `model`.
    imagegen_sdxl_enabled: bool = False
    imagegen_sdxl_url: str = "http://127.0.0.1:8091"
    # Third image service (ops/imagegen-krea: LUSTIFY V10 on Krea 2 Turbo via mflux). Model id: lustify.
    imagegen_krea_enabled: bool = False
    imagegen_krea_url: str = "http://127.0.0.1:8092"
    # Images page (talk to the image models directly, no chat model): where finished PNGs are saved.
    imagelab_output_dir: str = str(Path.home() / "Projects" / "AtomImages")

    # --- Assistant / memory ---
    auto_approve_assistant_actions: bool = False
    chat_mode: str = "auto"            # default chat mode: auto | manual | plan
    memory_inject_k: int = 4
    timezone: str = _local_tz()

    # --- Server / storage ---
    server_host: str = "127.0.0.1"
    server_port: int = 8787
    data_dir: Path = ROOT / "data"
    skills_dir: Path = Path.home() / ".atom-skills"          # user-level skills; projects add <folder>/.agents/skills (~/.atom is the JSON file)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "atom.db"

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"


def get_settings() -> Settings:
    return Settings()
