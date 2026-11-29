import json
import time
from importlib.metadata import version

from .config import API_BASE, estimate_cost_usd, load_settings


def smoke_request(client, model_id: str) -> dict:
    start = time.perf_counter()
    model_kwargs = {}

    if model_id.startswith(("gpt-5.4", "gpt-6-luna")):
        model_kwargs["reasoning_effort"] = "none"
    response = client.chat.completions.create(
        model=model_id,
        messages=[{"role": "user", "content": "Responde exactamente: CONEXION_OK"}],
        **model_kwargs,
        max_completion_tokens=64,
        store=False,
    )
    choice = response.choices[0]
    usage = response.usage
    text = (choice.message.content or "").strip()
    cost = None if usage is None else estimate_cost_usd(
        response.model, usage.prompt_tokens, usage.completion_tokens
    )
    return {
        "status": "ok" if text == "CONEXION_OK" and choice.finish_reason == "stop" else "unexpected_response",
        "requested_model": model_id,
        "returned_model": response.model,
        "response": text,
        "finish_reason": choice.finish_reason,
        "input_tokens": usage.prompt_tokens if usage else None,
        "output_tokens": usage.completion_tokens if usage else None,
        "estimated_cost_usd": cost,
        "latency_seconds": round(time.perf_counter() - start, 3),
    }


def main() -> int:
    try:
        settings = load_settings()
    except ValueError as exc:
        print(str(exc))
        return 1
    try:
        from openai import APIConnectionError, APIError, APITimeoutError, OpenAI
    except ImportError:
        print("Instala el SDK: python -m pip install -r requirements-openai.txt")
        return 1
    try:
        with OpenAI(api_key=settings.api_key, base_url=API_BASE,
                    timeout=30.0, max_retries=0) as client:
            result = smoke_request(client, settings.model_id)
        result["openai_sdk"] = version("openai")
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["status"] == "ok" else 2
    except APITimeoutError:
        print("Timeout. Revisa Usage antes de repetir: la solicitud pudo facturarse.")
    except APIConnectionError:
        print("Error de conexión. Revisa red y acceso a api.openai.com.")
    except APIError as exc:
        status = getattr(exc, "status_code", None)
        hints = {
            400: "Revisa parámetros y versión del SDK.",
            401: "Revisa la API key y su vigencia.",
            403: "Revisa permisos del proyecto y acceso al modelo.",
            404: "Revisa el ID y acceso al modelo.",
            429: "Revisa saldo, límites de gasto y tasa antes de reintentar.",
        }
        print(f"Error API HTTP {status}: {hints.get(status, 'Revisa el estado del servicio y Usage.')}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
