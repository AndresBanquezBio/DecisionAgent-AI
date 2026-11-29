import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
API_BASE = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-6-luna"


@dataclass(frozen=True)
class OpenAISettings:
    api_key: str = field(repr=False)
    model_id: str = DEFAULT_MODEL


def load_settings() -> OpenAISettings:
    """Existing environment variables take precedence over the root .env."""
    load_dotenv(ROOT / ".env", override=False)
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key or key in {"your_api_key", "sk-...", "TU_CLAVE"}:
        raise ValueError("Configura OPENAI_API_KEY en .env o en el entorno local.")
    model_id = os.environ.get("MODEL_ID", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    return OpenAISettings(api_key=key, model_id=model_id)


def estimate_cost_usd(
    model_id: str,
    input_tokens: int,
    output_tokens: int
):
    """Estimate standard uncached token costs in USD."""

    pricing = {
        "gpt-6-luna": (0.10, 0.50),
        "gpt-4o-mini": (0.15, 0.60),
        "gpt-4o": (2.50, 10.00),
        "gpt-5.4-mini": (0.75, 4.50),
    }

    for model, (a, b) in pricing.items():
        if model_id == model or model_id.startswith(model + "-"):

            # GPT-6 Luna long-context pricing.
            if model == "gpt-6-luna" and input_tokens > 272_000:
                a *= 2
                b *= 1.5

            return (
                input_tokens * a
                + output_tokens * b
            ) / 1_000_000

    return None