"""
LightRAG Configuration Settings
"""
import os
import tempfile
import logging
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional, Sequence, Any
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Resolve paths relative to the project root (so scripts work from any CWD)
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_BASE_PATH = _PROJECT_ROOT / "lightrag_storage"
_LOGGER = logging.getLogger(__name__)


def _llm_environment() -> tuple[str, str, str]:
    """Resolve the OpenAI-compatible LLM settings from deployment env vars.

    Groq uses the OpenAI wire format, but it has a different API key, base URL,
    and model catalogue.  A common deployment mistake is to set only
    ``GROQ_API_KEY`` (or put a Groq key in ``OPENAI_API_KEY``), which leaves the
    client pointed at api.openai.com.  Prefer an explicitly selected provider;
    otherwise a configured Groq key is enough to select Groq automatically.
    """
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()

    # Also handle the migration pattern used by many Spaces: the Groq key was
    # pasted into the existing OPENAI_API_KEY secret, but GROQ_API_KEY was not
    # created yet.  ``gsk_`` is Groq's key prefix and is not a valid OpenAI key.
    if not groq_key and openai_key.startswith("gsk_"):
        groq_key = openai_key

    configured_base = (
        os.getenv("OPENAI_API_BASE", "").strip()
        or os.getenv("OPENAI_BASE_URL", "").strip()
    )

    use_groq = provider == "groq" or (provider not in ("openai", "bytez") and bool(groq_key))
    if use_groq and groq_key:
        groq_base = os.getenv("GROQ_API_BASE", "").strip()
        # Never send a Groq key to api.openai.com, even if an old deployment
        # still has OPENAI_API_BASE set to the OpenAI default.
        if not groq_base and configured_base and "api.openai.com" not in configured_base.lower():
            groq_base = configured_base
        base = groq_base or "https://api.groq.com/openai/v1"
        groq_model = os.getenv("GROQ_LLM_MODEL", "").strip()
        legacy_model = os.getenv("LLM_MODEL", "").strip()
        # Do not carry an OpenAI-only name such as gpt-4o-mini over to Groq.
        # Keep older non-OpenAI model settings (the compatibility helper below
        # handles the retired llama-3.1-8b-instant value).
        if not groq_model and legacy_model.lower().startswith(("gpt-", "o1", "o3", "o4")):
            legacy_model = ""
        model = groq_model or legacy_model or "openai/gpt-oss-120b"
        return groq_key, base, model

    return (
        openai_key,
        configured_base or "https://api.openai.com/v1",
        os.getenv("LLM_MODEL", "").strip() or "gpt-4o-mini",
    )


def _effective_llm_model(model: str, base_url: str) -> str:
    """Keep a known retired Groq model from taking the whole chat endpoint down.

    Groq removed ``llama-3.1-8b-instant`` from the model catalog. Existing
    deployments may still carry that value in their environment, so use the
    currently available OpenAI open-weight model unless an explicit fallback is
    configured. Other custom model names are left untouched.
    """
    configured = (model or "").strip()
    if (
        configured == "llama-3.1-8b-instant"
        and "api.groq.com" in (base_url or "").lower()
    ):
        fallback = os.getenv("GROQ_FALLBACK_MODEL", "openai/gpt-oss-120b").strip()
        if fallback:
            _LOGGER.warning(
                "Configured Groq model %s is no longer available; using %s.",
                configured,
                fallback,
            )
            return fallback
    return configured


@dataclass
class LightRAGConfig:
    """Configuration for LightRAG system"""

    # API Settings (OpenAI-compatible: OpenAI, Groq, Ollama)
    # These use factories so settings are read when each config is created,
    # rather than once while the module is imported.
    openai_api_key: str = field(default_factory=lambda: _llm_environment()[0])
    openai_api_base: str = field(default_factory=lambda: _llm_environment()[1])
    llm_model: str = field(default_factory=lambda: _llm_environment()[2])
    llm_temperature: float = float(os.getenv("LLM_TEMPERATURE", "0.6"))
    llm_timeout: float = float(os.getenv("LLM_TIMEOUT", "60"))

    # Hard ceiling on reply length. ~90 words ≈ 130 tokens, so 220 is a
    # safety net, not the mechanism — asli kaam prompt karta hai.
    llm_max_tokens: int = int(os.getenv("LLM_MAX_TOKENS", "220"))

    # Bytez Configuration (GPT-5.1)
    bytez_api_key: str = os.getenv("BYTEZ_API_KEY", "")
    bytez_model: str = os.getenv("BYTEZ_MODEL", "openai/gpt-5.1")
    use_bytez: bool = os.getenv("USE_BYTEZ", "false").strip().lower() in ("1", "true", "yes", "y")

    # Embedding Settings
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    # Storage Paths
    base_path: str = os.getenv("LIGHTRAG_BASE_PATH", str(_DEFAULT_BASE_PATH))
    graph_path: str = str(Path(base_path) / "knowledge_graph.gpickle")
    chromadb_path: str = str(Path(base_path) / "chromadb")
    entity_index_path: str = str(Path(base_path) / "entity_index.json")

    # Extraction Settings
    chunk_size: int = 800
    chunk_overlap: int = 150

    # Retrieval Settings
    top_k_entities: int = 5
    top_k_chunks: int = 4
    similarity_threshold: float = 0.85

    # Entity Types
    entity_types: tuple = (
        "CONCEPT", "PERSON", "TEACHING", "VIRTUE",
        "PRACTICE", "DEITY", "SCRIPTURE", "PLACE"
    )

    # Relationship Types
    relationship_types: tuple = (
        "TEACHES", "EMBODIES", "LEADS_TO", "OPPOSES",
        "PART_OF", "MENTIONED_IN", "GUIDES", "EXPLAINS"
    )

    def __post_init__(self):
        """Storage directories banao — par read-only filesystem pe gir mat jao.

        AWS Lambda pe poora filesystem read-only hota hai, sirf /tmp likhne
        layak hai. Pehle yahan seedha os.makedirs tha, jo Lambda pe
        'Read-only file system' error deta tha — aur chunki LightRAGConfig()
        startup me banta hai, poora app hi nahi chalta tha aur har request
        500 deti thi.

        Yeh directories sirf LightRAG/ChromaDB ke liye hain, jo serving path
        me use hi nahi hote (RAG FAISS se chalta hai). Isliye na ban paayein
        toh bhi chalega — chupchaap /tmp pe shift ho jao.
        """
        try:
            os.makedirs(self.base_path, exist_ok=True)
            os.makedirs(self.chromadb_path, exist_ok=True)
        except OSError:
            fallback = Path(tempfile.gettempdir()) / "lightrag_storage"
            try:
                self.base_path = str(fallback)
                self.chromadb_path = str(fallback / "chromadb")
                self.graph_path = str(fallback / "knowledge_graph.gpickle")
                self.entity_index_path = str(fallback / "entity_index.json")
                os.makedirs(self.chromadb_path, exist_ok=True)
            except OSError:
                # Yahan tak aa gaye toh bhi serving path chalta rahega.
                pass


def get_llm(
    config: LightRAGConfig = None,
    temperature: float = None,
    streaming: bool = False,
    callbacks: Optional[Sequence[Any]] = None,
    max_tokens: int = None,
):
    """
    Factory function to create the LLM based on config.
    Returns either BytezGPT (GPT-5.1) or ChatOpenAI (OpenAI / Groq / Ollama).
    """
    if config is None:
        config = LightRAGConfig()

    temp = temperature if temperature is not None else config.llm_temperature
    max_tok = max_tokens if max_tokens is not None else config.llm_max_tokens

    if config.use_bytez and config.bytez_api_key:
        from .bytez_llm import BytezGPT
        # BytezGPT currently does not implement token streaming.
        return BytezGPT(
            model_id=config.bytez_model,
            api_key=config.bytez_api_key,
            temperature=temp,
        )
    else:
        from langchain_openai import ChatOpenAI
        model = _effective_llm_model(config.llm_model, config.openai_api_base)
        llm_kwargs = dict(
            model=model,
            base_url=config.openai_api_base,
            api_key=config.openai_api_key,
            temperature=temp,
            timeout=config.llm_timeout,
            max_tokens=max_tok,
            # 429 pe apne aap backoff karke retry — spiky traffic me yeh
            # sabse zyada kaam ki setting hai.
            max_retries=int(os.getenv("OPENAI_MAX_RETRIES", "3")),
            streaming=streaming,
            callbacks=list(callbacks) if callbacks else None,
        )
        # Groq's gpt-oss models spend part of max_tokens on hidden reasoning.
        # With the old default budget that could leave an otherwise successful
        # request with an empty visible answer. Low reasoning keeps replies
        # concise while preserving enough budget for the actual response.
        if (
            "api.groq.com" in (config.openai_api_base or "").lower()
            and model.startswith("openai/gpt-oss")
        ):
            llm_kwargs["reasoning_effort"] = os.getenv(
                "GROQ_REASONING_EFFORT", "low"
            ).strip() or "low"
        return ChatOpenAI(**llm_kwargs)


# Default configuration instance
default_config = LightRAGConfig()
