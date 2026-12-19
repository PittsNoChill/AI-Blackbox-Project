import json
import time
import urllib.error
import urllib.request
from typing import Any

from config import (
    DEFAULT_MODEL,
    MODEL_NUM_CTX,
    MODEL_NUM_PREDICT,
    MODEL_SEND_WINDOW,
    MODEL_WINDOW,
    MODEL_THINK,
    OLLAMA_BASE_URL,
    REQUEST_TIMEOUT_SECONDS,
)


class OllamaClientError(RuntimeError):
    """Raised when a request to the local Ollama server fails."""


def model_window(model: str = DEFAULT_MODEL, base_url: str = OLLAMA_BASE_URL, timeout: int = REQUEST_TIMEOUT_SECONDS) -> int:
    """
    The window a model gets when no size is asked for, or 0 when Ollama doesn't say.
    An empty request loads the model as it is set up in Ollama, which the next message would do anyway. Then Ollama tells
    the size. It is only read here, never set.
    """
    base = base_url.rstrip("/")
    load = urllib.request.Request(f"{base}/api/generate", json.dumps({"model": model, "stream": False}).encode("utf-8"),
                                  {"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(load, timeout=timeout) as response:
            response.read()
        with urllib.request.urlopen(f"{base}/api/ps", timeout=10) as response:
            running = json.loads(response.read().decode("utf-8"))["models"]
        name = model if ":" in model.rpartition("/")[2] else model + ":latest"
        return next((int(m.get("context_length") or 0) for m in running if m.get("name") == name), 0)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return 0                                # the message itself will show what is wrong


def send_chat(
    messages: list[dict[str, str]],
    model: str = DEFAULT_MODEL,
    base_url: str = OLLAMA_BASE_URL,
    timeout: int = REQUEST_TIMEOUT_SECONDS,
    num_ctx: int | None = None,
) -> dict[str, Any]:
    """
    Component A: Local AI Interface.
    Sends a list of chat messages to Ollama's /api/chat endpoint and returns
    the parsed response along with timing and token telemetry.
    """
    url = f"{base_url.rstrip('/')}/api/chat"
    options = {"num_predict": MODEL_NUM_PREDICT}
    if MODEL_SEND_WINDOW:                       # otherwise the size set in Ollama counts
        options["num_ctx"] = max(num_ctx or MODEL_NUM_CTX, MODEL_WINDOW)
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "think": MODEL_THINK,
        "options": options,
    }
    encoded_payload = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(
        url=url,
        data=encoded_payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    start_time = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_bytes = response.read()
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        raise OllamaClientError(
            f"Ollama returned HTTP {exc.code}: {error_body}"
        ) from exc
    except urllib.error.URLError as exc:
        raise OllamaClientError(
            f"Could not connect to Ollama at {url}. Is Ollama running? ({exc.reason})"
        ) from exc
    except TimeoutError as exc:
        raise OllamaClientError(
            f"Request to Ollama timed out after {timeout} seconds."
        ) from exc

    client_elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)

    try:
        raw_response = json.loads(raw_bytes.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise OllamaClientError(
            f"Ollama returned invalid JSON: {exc}"
        ) from exc

    message_obj = raw_response.get("message", {})
    assistant_content = message_obj.get("content", "")
    assistant_thinking = message_obj.get("thinking", "")

    eval_count = raw_response.get("eval_count")
    eval_duration_ns = raw_response.get("eval_duration")
    tokens_per_second = None
    if isinstance(eval_count, int) and isinstance(eval_duration_ns, int) and eval_duration_ns > 0:
        tokens_per_second = round(eval_count / (eval_duration_ns / 1_000_000_000), 2)

    telemetry = {
        "client_elapsed_ms": client_elapsed_ms,
        "total_duration_ns": raw_response.get("total_duration"),
        "load_duration_ns": raw_response.get("load_duration"),
        "prompt_eval_count": raw_response.get("prompt_eval_count"),
        "prompt_eval_cached_count": raw_response.get("prompt_eval_cached_count"),
        "prompt_eval_duration_ns": raw_response.get("prompt_eval_duration"),
        "eval_count": eval_count,
        "eval_duration_ns": eval_duration_ns,
        "tokens_per_second": tokens_per_second,
        "done_reason": raw_response.get("done_reason"),
    }

    return {
        "model": raw_response.get("model", model),
        "assistant_content": assistant_content,
        "assistant_thinking": assistant_thinking,
        "telemetry": telemetry,
        "raw_response": raw_response,
    }
