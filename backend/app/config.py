from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SECRET = "change-me-in-env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # ---- LLM providers (any subset; tried in LLM_PROVIDERS order)
    llm_providers: str = "anthropic,groq,ollama"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "medium"  # low | medium | high | xhigh | max
    anthropic_max_tokens: int = 32000
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    ollama_base_url: str = "http://localhost:11434"
    ollama_chat_model: str = "qwen3:4b"
    ollama_timeout_s: int = 600
    cheap_llm: str = "ollama"  # provider for small jobs (test inputs); falls through to the others on any problem
    cheap_timeout_s: int = 150
    llm_cache: bool = True  # identical prompts reuse the stored answer (saves quota during benchmarks)

    # ---- Auth: leave ADMIN_PASSWORD empty for an open localhost tool; set it to require a login
    admin_username: str = "admin"
    admin_password: str = ""
    session_secret: str = DEFAULT_SECRET
    session_max_age_s: int = 12 * 3600
    cookie_secure: bool = False  # set true when served over HTTPS
    login_attempts_per_minute: int = 5

    # ---- Sandbox (Docker is the only execution environment)
    sandbox_image: str = "rust-migrator-sandbox:3"
    sandbox_memory: str = "2g"
    sandbox_cpus: str = "2"
    sandbox_pids: int = 256

    # ---- Limits
    max_concurrent_jobs: int = 2
    max_upload_bytes: int = 2_000_000
    max_files: int = 120
    max_file_chars: int = 200_000
    run_timeout_s: int = 20
    build_timeout_s: int = 420
    max_output_bytes: int = 1_000_000

    # ---- Pipeline budgets
    # Benchmark switches, comma separated: contract, targeting, minimize, repair, unit, items, ub, bridge (turn a feature off)
    ablate: str = ""
    unit_tests: bool = True  # function-level verification after the program-level check passes
    bridges: bool = True  # build and test incremental-migration bridges (PyO3 / C ABI) for migrated modules
    item_translation: bool = True  # translate per function/class (skeleton first) instead of whole files
    item_threshold_loc: int = 60  # files smaller than this are translated whole
    parallel_translate: int = 3  # modules translated at the same time (LLM calls only)
    max_module_fix_attempts: int = 3
    max_item_fix_attempts: int = 2
    max_verify_attempts: int = 4
    coverage_target: float = 0.95
    max_tests: int = 40
    exploration_runs: int = 80
    targeted_rounds: int = 2

    def off(self, feature: str) -> bool:
        return feature in {x.strip() for x in self.ablate.split(",")}

    @property
    def login_required(self) -> bool:
        return bool(self.admin_password)


settings = Settings()


def config_problems(s: Settings = settings) -> list[str]:
    """Settings that make the app unsafe to start."""
    problems = []
    if s.admin_password and (s.session_secret == DEFAULT_SECRET or len(s.session_secret) < 16):
        problems.append("SESSION_SECRET must be a random string of at least 16 characters when ADMIN_PASSWORD is set")
    if s.anthropic_effort not in ("low", "medium", "high", "xhigh", "max"):
        problems.append("ANTHROPIC_EFFORT must be low, medium, high, xhigh or max")
    return problems
