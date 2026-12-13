"""Central configuration for IncidentLens AI.

All settings can be overridden with environment variables prefixed with ``IL_``
(for example ``IL_OLLAMA_MODEL=qwen2.5-1.5b-instruct``) or via a ``.env`` file in
the project root. Secrets such as ``ANTHROPIC_API_KEY`` are read directly by the
provider SDK and are never stored in this object.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="IL_",
        env_file=str(PROJECT_ROOT / ".env"),
        extra="ignore",
    )

    # ---- filesystem -------------------------------------------------------
    project_root: Path = PROJECT_ROOT
    data_dir: Path = PROJECT_ROOT / "data"
    knowledge_base_dir: Path = PROJECT_ROOT / "knowledge_base"
    results_dir: Path = PROJECT_ROOT / "results"

    # ---- sample application -------------------------------------------------
    shop_api_host: str = "127.0.0.1"
    shop_api_port: int = 8000
    payment_gateway_port: int = 8001
    worker_metrics_port: int = 9101
    database_url: str = "postgresql+psycopg2://shop:shop@127.0.0.1:5432/shop"
    # Monitoring DSN used by the read-only MCP database tool (plain libpq DSN).
    monitor_dsn: str = "host=127.0.0.1 port=5432 dbname=shop user=shop password=shop connect_timeout=3"
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout: float = 3.0
    seed_products: int = 200
    seed_customers: int = 500
    seed_orders: int = 1500

    # How the fault injector controls PostgreSQL: "docker" (compose container) or "none".
    db_control: str = "docker"
    db_container_name: str = "incidentlens-postgres"

    # Shared secret for the in-app chaos hook. Local-only, never exposed via MCP.
    chaos_token: str = "local-chaos-token"

    # ---- observability backends --------------------------------------------
    prometheus_url: str = "http://127.0.0.1:9090"

    # ---- LLM -----------------------------------------------------------------
    llm_provider: str = "ollama"  # "ollama" | "anthropic"
    ollama_host: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5-3b-instruct"
    anthropic_model: str = "claude-opus-5-5"
    llm_temperature: float = 0.1
    llm_num_ctx: int = 8192
    llm_timeout_s: float = 300.0
    llm_max_retries: int = 2
    agent_max_tool_rounds: int = 1
    agent_max_followup_calls: int = 2

    # ---- RAG -----------------------------------------------------------------
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    rag_collection: str = "runbooks"
    rag_chunk_size: int = 900
    rag_chunk_overlap: int = 150
    rag_top_k: int = 4

    # ---- MCP -----------------------------------------------------------------
    mcp_tool_timeout_s: float = 30.0
    mcp_tool_retries: int = 1

    # ---- incident history ----------------------------------------------------
    incident_db: Path | None = Field(default=None)

    # ---- derived paths -------------------------------------------------------
    @property
    def telemetry_dir(self) -> Path:
        return self.data_dir / "telemetry"

    @property
    def log_dir(self) -> Path:
        return self.telemetry_dir / "logs"

    @property
    def trace_dir(self) -> Path:
        return self.telemetry_dir / "traces"

    @property
    def runtime_dir(self) -> Path:
        return self.data_dir / "runtime"

    @property
    def runtime_config_path(self) -> Path:
        return self.runtime_dir / "app_config.json"

    @property
    def deployments_path(self) -> Path:
        return self.data_dir / "deployments" / "deployments.jsonl"

    @property
    def run_dir(self) -> Path:
        return self.data_dir / "run"

    @property
    def chroma_dir(self) -> Path:
        return self.data_dir / "chroma"

    @property
    def ground_truth_dir(self) -> Path:
        """Fault-injection labels. Only the simulator and evaluator may touch this."""
        return self.data_dir / "ground_truth"

    @property
    def incident_db_path(self) -> Path:
        return self.incident_db or (self.data_dir / "incidents.db")

    @property
    def shop_api_url(self) -> str:
        return f"http://{self.shop_api_host}:{self.shop_api_port}"

    @property
    def payment_gateway_url(self) -> str:
        return f"http://127.0.0.1:{self.payment_gateway_port}"

    def ensure_dirs(self) -> None:
        for p in (
            self.log_dir,
            self.trace_dir,
            self.runtime_dir,
            self.deployments_path.parent,
            self.run_dir,
            self.ground_truth_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    s = Settings()
    s.ensure_dirs()
    return s
