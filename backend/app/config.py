"""Environment-backed runtime settings for the Me-Mex backend process.

Import ``settings`` from here for env vars and shared limits (session transcript,
Supervisor passes, graph candidate caps, LLM budgets, traversal, etc.).
"""

import os
from pathlib import Path

from dotenv import load_dotenv

from app.colab_urls import (
    colab_inference_base_url,
    colab_inference_configured,
    colab_vllm_api_base,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BACKEND_DIR.parent

env_file = os.getenv("ENV_FILE")
if env_file:
    load_dotenv(dotenv_path=Path(env_file))
elif os.getenv("TESTING") == "1":
    load_dotenv(dotenv_path=BACKEND_DIR / ".env.test")
else:
    load_dotenv(dotenv_path=BACKEND_DIR / ".env")


def _env_bool(name: str, default: str = "false") -> bool:
    """Interpret an environment variable as a boolean flag.

    Args:
        name: Environment variable name.
        default: String default when unset (parsed with the same truthy rules).

    Returns:
        True when the value is ``1``, ``true``, or ``yes`` (case-insensitive).
    """
    return os.getenv(name, default).lower() in ("1", "true", "yes")


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    """Parse an integer env var, falling back to ``default`` on empty or invalid input."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return max(minimum, default)
    try:
        return max(minimum, int(raw))
    except ValueError:
        return max(minimum, default)


def _optional_int(name: str) -> int | None:
    """Parse an optional integer from the environment, or None when empty.

    Args:
        name: Environment variable name.

    Returns:
        Parsed int, or ``None`` if the variable is missing or blank.
    """
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    return int(raw)


class Settings:
    """Central configuration for HTTP server, Mongo, LLM gateways, and agent token budgets."""

    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8000"))
    MONGO_URI: str = os.getenv("MONGO_URI", "mongodb://localhost:27017")

    @property
    def DB_NAME(self) -> str:
        """Mongo database name for graph and approval collections."""
        return os.getenv("DB_NAME", "me-mex")

    # Remote inference — one gateway host; code appends /v1 (chat) and /v1/decision/score paths
    @property
    def COLAB_INFERENCE_BASE_URL(self) -> str:
        """Base URL for the Colab-hosted inference gateway (chat and decision routes)."""
        return colab_inference_base_url()

    @property
    def colab_inference_configured(self) -> bool:
        """Whether remote Colab inference env vars are present and usable."""
        return colab_inference_configured()

    @property
    def colab_vllm_api_base(self) -> str:
        """OpenAI-compatible vLLM API base derived from the Colab inference host."""
        return colab_vllm_api_base()

    LLM_MODEL_NAME: str = os.getenv("LLM_MODEL_NAME", "mistralai/Ministral-3-8B-Reasoning-2512")
    LLM_TIMEOUT: float = float(os.getenv("LLM_TIMEOUT", "180.0"))
    # stub | live — chat completions from worker agents (pytest: backend/.env.test)
    CHAT_LLM_MODE: str = os.getenv("CHAT_LLM_MODE", "live").lower()
    # mock | live — gateway reranker POST /decision/score (pytest: backend/.env.test)
    DECISION_SCORER_MODE: str = os.getenv("DECISION_SCORER_MODE", "live").lower()

    # Token / context budgets (passage packing + agent calls)
    LLM_MODEL_MAX_LEN: int = int(os.getenv("LLM_MODEL_MAX_LEN", "12288"))
    LLM_COMPLETION_RESERVE_TOKENS: int = int(os.getenv("LLM_COMPLETION_RESERVE_TOKENS", "2048"))
    LLM_PROMPT_OVERHEAD_TOKENS: int = int(os.getenv("LLM_PROMPT_OVERHEAD_TOKENS", "4000"))
    LLM_PASSAGE_CHARS_PER_TOKEN: float = float(os.getenv("LLM_PASSAGE_CHARS_PER_TOKEN", "3.0"))
    LLM_PASSAGE_SAFETY_FACTOR: float = float(os.getenv("LLM_PASSAGE_SAFETY_FACTOR", "0.86"))
    INGEST_EXTRACTION_SUMMARY_MAX_CHARS: int = int(
        os.getenv("INGEST_EXTRACTION_SUMMARY_MAX_CHARS", "2400")
    )
    INGEST_PASSAGE_MAX_CHARS: int | None = _optional_int("INGEST_PASSAGE_MAX_CHARS")
    INGEST_PASSAGE_TARGET_MIN_CHARS: int = int(os.getenv("INGEST_PASSAGE_TARGET_MIN_CHARS", "3000"))
    LLM_COMPLETION_MAX_TOKENS: int = int(os.getenv("LLM_COMPLETION_MAX_TOKENS", "2048"))
    CONSOLIDATION_MAX_TOKENS: int = int(os.getenv("CONSOLIDATION_MAX_TOKENS", "3072"))
    CHAT_COMPLETION_MAX_TOKENS: int = int(os.getenv("CHAT_COMPLETION_MAX_TOKENS", "1024"))
    DOCK_STREAM_MAX_TOKENS: int = int(os.getenv("DOCK_STREAM_MAX_TOKENS", "220"))
    WORKFLOW_AGENT_MAX_TOKENS: int = int(os.getenv("WORKFLOW_AGENT_MAX_TOKENS", "256"))
    SUPERVISOR_COMPLETION_FLOOR: int = int(os.getenv("SUPERVISOR_COMPLETION_FLOOR", "768"))
    SUPERVISOR_COMPLETION_MAX_TOKENS: int = int(
        os.getenv("SUPERVISOR_COMPLETION_MAX_TOKENS", "3072")
    )
    INGEST_EXTRACTION_CONCURRENCY: int = int(os.getenv("INGEST_EXTRACTION_CONCURRENCY", "2"))
    GIST_SUMMARY_CONCURRENCY: int = int(
        os.getenv("GIST_SUMMARY_CONCURRENCY") or os.getenv("INGEST_EXTRACTION_CONCURRENCY", "4")
    )
    SKIP_ARXIV_TITLE_LOOKUP: bool = _env_bool("SKIP_ARXIV_TITLE_LOOKUP", "false")

    # Graph traversal (RetrievalWorker BFS)
    MAX_TRAVERSAL_DEPTH: int = int(os.getenv("MAX_TRAVERSAL_DEPTH", "5"))
    RETRIEVAL_TRAVERSAL_TOP_K: int = int(os.getenv("RETRIEVAL_TRAVERSAL_TOP_K", "3"))
    RETRIEVAL_MAX_NODES_SCORED: int = _env_int("RETRIEVAL_MAX_NODES_SCORED", 200, minimum=4)
    RETRIEVAL_MIN_SCORE: float = float(os.getenv("RETRIEVAL_MIN_SCORE", "0.25"))
    DEGREE_THRESHOLD: int = int(os.getenv("DEGREE_THRESHOLD", "7"))
    REORG_PARTITION_MAX_TOKENS: int = int(os.getenv("REORG_PARTITION_MAX_TOKENS", "8192"))
    REORG_PARTITION_ENABLE_REASONING: bool = _env_bool("REORG_PARTITION_ENABLE_REASONING", "false")

    # Session checkpoint / turn plane (transcript, ref_bindings, routing hints bounds, Supervisor menu)
    TRANSCRIPT_MAX_TURNS: int = _env_int("TRANSCRIPT_MAX_TURNS", 50, minimum=1)
    TRANSCRIPT_TURN_MAX_CHARS: int = _env_int("TRANSCRIPT_TURN_MAX_CHARS", 2000, minimum=256)
    TURN_JOURNAL_MAX_ENTRIES: int = _env_int("TURN_JOURNAL_MAX_ENTRIES", 50, minimum=1)
    ROUTING_MEMORY_RECENT_TURNS: int = _env_int("ROUTING_MEMORY_RECENT_TURNS", 6, minimum=1)
    ROUTING_MEMORY_TURN_MAX_CHARS: int = _env_int("ROUTING_MEMORY_TURN_MAX_CHARS", 500, minimum=64)
    ROUTING_MEMORY_GRAPH_CHANGES: int = _env_int("ROUTING_MEMORY_GRAPH_CHANGES", 4, minimum=1)
    ROUTING_MEMORY_SUMMARY_MAX_CHARS: int = _env_int(
        "ROUTING_MEMORY_SUMMARY_MAX_CHARS", 1200, minimum=256
    )
    MAX_SUPERVISOR_PASSES: int = _env_int("MAX_SUPERVISOR_PASSES", 2, minimum=1)
    RESOLUTION_MENU_CAP: int = _env_int("RESOLUTION_MENU_CAP", 32, minimum=4)
    # Reference bind (−1 mentions): scorer BFS from seeds — O(depth × frontier) HTTP hops, not LLM
    RESOLUTION_BIND_MAX_DEPTH: int = _env_int("RESOLUTION_BIND_MAX_DEPTH", 5, minimum=0)
    RESOLUTION_BIND_TOP_K: int = _env_int("RESOLUTION_BIND_TOP_K", 3, minimum=1)
    RESOLUTION_BIND_MAX_NODES_SCORED: int = _env_int(
        "RESOLUTION_BIND_MAX_NODES_SCORED", 200, minimum=4
    )
    RESOLUTION_BIND_MIN_SCORE: float = float(os.getenv("RESOLUTION_BIND_MIN_SCORE", "0.25"))
    INTRADOC_BG_SLEEP_S: float = float(os.getenv("INTRADOC_BG_SLEEP_S", "0"))

    HTTPX_MAX_CONNECTIONS: int = int(os.getenv("HTTPX_MAX_CONNECTIONS", "20"))
    HTTPX_MAX_KEEPALIVE: int = int(os.getenv("HTTPX_MAX_KEEPALIVE", "10"))

    @property
    def CHECKPOINTS_DIR(self) -> str:
        """Filesystem directory for per-thread LangGraph JSON checkpoints."""
        return os.getenv("CHECKPOINTS_DIR", str(BACKEND_DIR / "data" / "checkpoints"))

    @property
    def DECISION_TRAINING_DIR(self) -> str:
        """Directory for persisted decision-model training artifacts."""
        return os.getenv(
            "DECISION_TRAINING_DIR",
            str(BACKEND_DIR / "data" / "decision_training"),
        )

    @property
    def DECISION_TRACE_DIR(self) -> str:
        """Directory for optional decision scorer trace logs."""
        return os.getenv("DECISION_TRACE_DIR", str(BACKEND_DIR / "logs" / "decision_traces"))

    DECISION_TRACE_ENABLED: bool = _env_bool(
        "DECISION_TRACE_ENABLED",
        "true" if os.getenv("TESTING") != "1" else "false",
    )

    @property
    def PIPELINE_METRICS_DIR(self) -> str:
        """Directory for ingest and agent pipeline timing/metrics logs."""
        return os.getenv("PIPELINE_METRICS_DIR", str(BACKEND_DIR / "logs" / "pipeline_metrics"))

    PIPELINE_METRICS_ENABLED: bool = _env_bool(
        "PIPELINE_METRICS_ENABLED",
        "true" if os.getenv("TESTING") != "1" else "false",
    )

    @property
    def ROUTING_TURN_LOG_DIR(self) -> str:
        """Directory for dock routing-turn JSONL (SFT/RL dataset export)."""
        return os.getenv("ROUTING_TURN_LOG_DIR", str(BACKEND_DIR / "logs" / "routing_turns"))

    ROUTING_TURN_LOG_ENABLED: bool = _env_bool(
        "ROUTING_TURN_LOG_ENABLED",
        "true" if os.getenv("TESTING") != "1" else "false",
    )

    ROUTING_TURN_TEXT_MAX_CHARS: int = _env_int("ROUTING_TURN_TEXT_MAX_CHARS", 8000, minimum=256)

    ROUTING_TURN_RAW_TEXT_MAX_CHARS: int = _env_int(
        "ROUTING_TURN_RAW_TEXT_MAX_CHARS", 512, minimum=0
    )

    @property
    def TURN_LEDGER_LOG_DIR(self) -> str:
        """Alias for dock turn ledger JSONL (same files as ``ROUTING_TURN_LOG_DIR``)."""
        return os.getenv("TURN_LEDGER_LOG_DIR", self.ROUTING_TURN_LOG_DIR)

    LLM_TRACE_LOG_ENABLED: bool = _env_bool(
        "LLM_TRACE_LOG_ENABLED",
        "true" if os.getenv("TESTING") != "1" else "false",
    )


settings = Settings()
