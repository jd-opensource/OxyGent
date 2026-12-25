# Application configuration — JSON file + environment-specific overrides + .env support.
# See README.md (Configuration Overview) for the full config reference.
#
# Loading priority (lowest → highest):
#   1. Dataclass hardcoded defaults
#   2. config.json → "default" block
#   3. config.json → environment block (e.g. "development" / "production")
#   4. .env file variables (via python-dotenv)
#   5. Real system environment variables (always win)
#
# The active environment is determined by OXYSOURCING_ENV (default: "development").
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("oxysourcing.config")


@dataclass
class TritonEmbeddingConfig:
    url: str = "http://localhost:8001/v2/models/embedding/infer"
    batch_size: int = 32
    max_concurrent: int = 4


@dataclass
class OpenAIEmbeddingConfig:
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = "text-embedding-ada-002"
    batch_size: int = 100
    max_concurrent: int = 4


@dataclass
class VearchConfig:
    master_url: str = "http://localhost:8817"
    router_url: str = "http://localhost:9001"
    db_name: str = "oxysourcing"
    max_concurrent: int = 8
    delete_on_pool_remove: bool = False


@dataclass
class ServerConfig:
    host: str = "0.0.0.0"
    port: int = 8080


@dataclass
class VisualizationConfig:
    method: str = "tsne"
    perplexity: int = 30


@dataclass
class LLMConfig:
    api_key: str = "EMPTY"
    base_url: str = "http://localhost:8080/v1/chat/completions"
    model: str = ""
    # Cost-per-1k-tokens, USD. Defaulted to 0 so self-hosted deployments
    # don't see misleading dollar figures; users running OpenAI/Anthropic
    # set these in config.json to surface real cost in the Prompts dashboard.
    cost_per_1k_input: float = 0.0
    cost_per_1k_output: float = 0.0


@dataclass
class ESConfig:
    hosts: str | list[str] = "http://localhost:9200"
    user: str = ""
    password: str = ""
    index_prefix: str = "oxysourcing"
    timeout: int = 60
    bulk_size: int = 500
    max_retries: int = 3
    delete_on_pool_remove: bool = False


@dataclass
class AppConfig:
    triton: TritonEmbeddingConfig = field(default_factory=TritonEmbeddingConfig)
    openai: OpenAIEmbeddingConfig = field(default_factory=OpenAIEmbeddingConfig)
    vearch: VearchConfig = field(default_factory=VearchConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    es: ESConfig = field(default_factory=ESConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    visualization: VisualizationConfig = field(default_factory=VisualizationConfig)


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

_config: AppConfig | None = None


def _deep_merge(base: dict, overlay: dict) -> dict:
    """Recursively merge `overlay` into a copy of `base`. Overlay wins on
    leaf-value conflicts; dicts are merged recursively; non-dict values are
    replaced outright."""
    merged = dict(base)
    for k, v in overlay.items():
        if k in merged and isinstance(merged[k], dict) and isinstance(v, dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def get_config() -> AppConfig:
    """Build and cache the singleton AppConfig.

    Call order:
      1. Load .env file (if python-dotenv is installed)
      2. Read config.json → deep-merge default + env-specific block
      3. Apply the merged dict to the dataclass tree
      4. Apply OXYSOURCING_* environment variable overrides (highest priority)
    """
    global _config
    if _config is not None:
        return _config

    # ---- 1. Load .env file ------------------------------------------------
    try:
        from dotenv import load_dotenv
        # override=False: real env vars always win over .env entries.
        load_dotenv(override=False)
    except ImportError:
        # python-dotenv is optional; if not installed, skip silently.
        pass

    # ---- 2. Determine environment -----------------------------------------
    env = os.environ.get("OXYSOURCING_ENV") or "development"

    # ---- 3. Load config.json ----------------------------------------------
    config = AppConfig()
    project_root = Path(__file__).resolve().parent.parent

    config_path = project_root / "config.json"
    if config_path.exists():
        try:
            with open(config_path, encoding="utf-8") as f:
                raw = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Failed to parse config.json: %s — using defaults", e)
            raw = {}

        # Deep-merge: default ← environment-specific block
        merged = _deep_merge(raw.get("default", {}), raw.get(env, {}))

        # ---- 4. Apply merged config to dataclass --------------------------
        def apply(obj, data: dict):
            """Set attributes on `obj` from `data`, skipping unknown keys and
            internal markers like _comment."""
            for k, v in data.items():
                if k.startswith("_"):
                    continue
                if hasattr(obj, k):
                    setattr(obj, k, v)

        if "embedding" in merged:
            emb = merged["embedding"]
            if "triton" in emb:
                apply(config.triton, emb["triton"])
            if "openai" in emb:
                apply(config.openai, emb["openai"])
            # Backwards compat: old flat embedding config (key + model only).
            if "backend" in emb:
                if emb.get("openai_api_key"):
                    config.openai.api_key = emb["openai_api_key"]
                if emb.get("openai_base_url"):
                    config.openai.base_url = emb["openai_base_url"]
        if "vector_backends" in merged:
            if "vearch" in merged["vector_backends"]:
                apply(config.vearch, merged["vector_backends"]["vearch"])
        if "server" in merged:
            apply(config.server, merged["server"])
        if "visualization" in merged:
            apply(config.visualization, merged["visualization"])
        if "llm" in merged:
            apply(config.llm, merged["llm"])
        if "es" in merged:
            apply(config.es, merged["es"])
    else:
        logger.info("No config.json found at %s — using dataclass defaults", config_path)

    # ---- 5. Environment variable overlay (highest priority) ---------------
    env_map = {
        "OXYSOURCING_OPENAI_API_KEY": ("openai", "api_key"),
        "OXYSOURCING_ES_USER": ("es", "user"),
        "OXYSOURCING_ES_PASSWORD": ("es", "password"),
        "OXYSOURCING_LLM_API_KEY": ("llm", "api_key"),
    }
    for env_key, (section, attr) in env_map.items():
        val = os.environ.get(env_key)
        if val is not None:
            setattr(getattr(config, section), attr, val)

    logger.info("Config loaded for environment: %s", env)

    _config = config
    return _config
