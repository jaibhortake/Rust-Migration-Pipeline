from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SECRET = "change-me-in-env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # ---- LLM providers (any subset; tried in LLM_PROVIDERS order)
    llm_providers: str = "anthropic,azure,groq,ollama"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "medium"  # low | medium | high | xhigh | max
    anthropic_max_tokens: int = 32000
    azure_openai_endpoint: str = ""  # https://<resource>.openai.azure.com
    azure_openai_api_key: str = ""
    azure_openai_model: str = "gpt-5-mini"  # deployment name
    azure_openai_api_version: str = "2025-04-01-preview"
    azure_openai_effort: str = "medium"  # minimal | low | medium | high
    azure_openai_max_tokens: int = 32000
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    ollama_base_url: str = "http://localhost:11434"
    ollama_chat_model: str = "qwen3:4b"
    ollama_timeout_s: int = 600
    ollama_num_ctx: int = 16384
    cheap_llm: str = "ollama"  # provider for small jobs (test inputs); falls through to the others on any problem
    cheap_timeout_s: int = 150
    llm_cache: bool = True  # identical prompts reuse the stored answer (saves quota during benchmarks)
    llm_cache_days: int = 30  # older cached answers are deleted at start-up
    max_llm_calls_per_job: int = 600  # hard stop for a runaway migration; 0 = no limit

    # ---- Auth: leave ADMIN_PASSWORD empty for an open localhost tool; set it to require a login
    admin_username: str = "admin"
    admin_password: str = ""
    session_secret: str = DEFAULT_SECRET
    session_max_age_s: int = 12 * 3600
    cookie_secure: bool = False  # set true when served over HTTPS
    login_attempts_per_minute: int = 5
    # Host names the server answers to. Anything else is refused, which stops DNS-rebinding pages from reading a
    # localhost tool. Add your host name here (comma separated) when serving it on a network.
    allowed_hosts: str = "localhost,127.0.0.1,[::1]"

    # ---- Sandbox (Docker is the only execution environment)
    sandbox_image: str = "rust-migrator-sandbox:4"
    sandbox_memory: str = "2g"
    sandbox_cpus: str = "2"
    sandbox_pids: int = 256

    # Optional directory with your own ontology.toml and skills/*.md (see app/knowledge)
    knowledge_dir: str = ""

    # ---- Limits
    max_concurrent_jobs: int = 2
    max_upload_bytes: int = 2_000_000
    max_files: int = 120
    max_file_chars: int = 200_000
    run_timeout_s: int = 20
    build_timeout_s: int = 420
    max_output_bytes: int = 1_000_000

    # ---- Pipeline budgets
    # Benchmark switches, comma separated: contract, targeting, minimize, repair, unit, items, ub, bridge, enrich, skills, mutants
    ablate: str = ""
    unit_tests: bool = True  # function-level verification after the program-level check passes
    enrichment: bool = True  # describe every source unit and its target before translating (methodology phase 2)
    max_unit_chars: int = 160_000  # source sent to the model for one module; larger modules are refused, never cut
    mutation_tests: bool = True  # plant bugs in the finished Rust, measure how many the tests catch, add tests for the rest
    max_mutants: int = 20
    cache_salt: str = ""  # a different value makes the LLM cache miss: independent repeats in the benchmark
    bridges: bool = True  # build and test incremental-migration bridges (PyO3 / C ABI) for migrated modules
    item_translation: bool = True  # translate per function/class (skeleton first) instead of whole files
    item_threshold_loc: int = 400  # smaller files are translated whole: the model sees all of the source and it fits one reply
    parallel_translate: int = 3  # modules translated at the same time (LLM calls only)
    max_module_fix_attempts: int = 3
    max_item_fix_attempts: int = 2
    max_verify_attempts: int = 4  # repair rounds without progress; twice as many in total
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
    if s.azure_openai_api_key and not s.azure_openai_endpoint.startswith("https://"):
        problems.append("AZURE_OPENAI_ENDPOINT must be the https:// address of your resource when AZURE_OPENAI_API_KEY is set")
    return problems
