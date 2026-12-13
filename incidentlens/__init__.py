"""IncidentLens AI — multi-agent production incident investigator."""

import os

try:  # make .env values (e.g. ANTHROPIC_API_KEY, HF_HUB_DISABLE_XET) visible to SDKs
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"), override=False)
except ImportError:  # pragma: no cover
    pass

os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")  # ChromaDB telemetry off

__version__ = "0.1.0"
