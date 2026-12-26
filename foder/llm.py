"""
LLM client — communicates with Ollama via HTTP.
Designed so the backend can be swapped by changing this module.
Supports both streaming and non-streaming modes with persistent HTTP keep-alive.

Performance & telemetry:
- Reuses a module-level httpx.Client so TCP connections stay warm across turns.
- Passes explicit num_ctx, num_predict, and keep_alive options to Ollama.
- Provides warm_up_model() to preload the model before the first user turn.
- Captures real BPE token counts AND nanosecond eval durations from Ollama
  to expose accurate prompt_tps / eval_tps throughput metrics.
"""

import json as _json
import time
import threading
import httpx
import foder.config as config
from collections.abc import Iterator


class LLMError(Exception):
    pass


# ── Persistent HTTP client ────────────────────────────────────────────────────

_client: httpx.Client | None = None
_client_lock = threading.Lock()


def _get_client() -> httpx.Client:
    """Return a shared httpx.Client with keep-alive connection pooling."""
    global _client
    with _client_lock:
        if _client is None or _client.is_closed:
            _client = httpx.Client(
                limits=httpx.Limits(max_keepalive_connections=4, max_connections=8),
                timeout=httpx.Timeout(connect=15.0, read=config.LLM_TIMEOUT, write=30.0, pool=15.0),
            )
        return _client


def close_client() -> None:
    """Close the shared httpx.Client (best effort)."""
    global _client
    with _client_lock:
        if _client is not None and not _client.is_closed:
            try:
                _client.close()
            except Exception:
                pass
        _client = None


def _build_options() -> dict:
    """Build Ollama generation options dict from runtime config."""
    opts: dict = {
        "temperature": config.LLM_TEMPERATURE,
        "top_p": 0.9,
    }
    if config.LLM_NUM_CTX > 0:
        opts["num_ctx"] = config.LLM_NUM_CTX
    if config.LLM_NUM_PREDICT > 0:
        opts["num_predict"] = config.LLM_NUM_PREDICT
    return opts


# ── Token & throughput counters ───────────────────────────────────────────────

_last_prompt_tokens: int = 0
_last_response_tokens: int = 0
_last_prompt_eval_ns: int = 0
_last_eval_ns: int = 0

_session_prompt_tokens: int = 0
_session_response_tokens: int = 0
_session_prompt_eval_ns: int = 0
_session_eval_ns: int = 0


def _record_metrics(data: dict) -> None:
    """Capture token counts and eval durations from an Ollama response chunk."""
    global _last_prompt_tokens, _last_response_tokens
    global _last_prompt_eval_ns, _last_eval_ns
    global _session_prompt_tokens, _session_response_tokens
    global _session_prompt_eval_ns, _session_eval_ns

    pt = data.get("prompt_eval_count", 0) or 0
    rt = data.get("eval_count", 0) or 0
    p_ns = data.get("prompt_eval_duration", 0) or 0
    e_ns = data.get("eval_duration", 0) or 0

    _last_prompt_tokens = pt
    _last_response_tokens = rt
    _last_prompt_eval_ns = p_ns
    _last_eval_ns = e_ns

    _session_prompt_tokens += pt
    _session_response_tokens += rt
    _session_prompt_eval_ns += p_ns
    _session_eval_ns += e_ns


def _tokens_per_sec(tokens: int, duration_ns: int) -> float:
    """Convert token count and nanosecond duration to tokens/sec."""
    if tokens <= 0 or duration_ns <= 0:
        return 0.0
    return tokens / (duration_ns / 1e9)


def list_models() -> list[str]:
    """Query Ollama for all locally available models."""
    try:
        response = _get_client().get(f"{config.OLLAMA_BASE_URL}/api/tags", timeout=10.0)
        response.raise_for_status()
    except httpx.ConnectError:
        raise LLMError(
            f"Cannot connect to Ollama at {config.OLLAMA_BASE_URL}. "
            "Is Ollama running? Try: ollama serve"
        )
    except httpx.HTTPStatusError as e:
        raise LLMError(f"Ollama returned HTTP {e.response.status_code}: {e.response.text}")

    models = response.json().get("models", [])
    return [m["name"] for m in models]


def warm_up_model(background: bool = True) -> None:
    """
    Preload the active model into Ollama memory so the first prompt avoids
    cold-start load latency. Silently ignores errors (best effort only).
    """
    def _ping() -> None:
        try:
            _get_client().post(
                f"{config.OLLAMA_BASE_URL}/api/generate",
                json={
                    "model": config.OLLAMA_MODEL,
                    "prompt": "",
                    "stream": False,
                    "keep_alive": config.LLM_KEEP_ALIVE,
                },
                timeout=15.0,
            )
        except Exception:
            pass

    if background:
        threading.Thread(target=_ping, daemon=True, name="foder-ollama-warmup").start()
    else:
        _ping()


def chat(messages: list[dict]) -> str:
    """Send messages and return the full response string (non-streaming)."""
    payload = {
        "model": config.OLLAMA_MODEL,
        "messages": messages,
        "stream": False,
        "keep_alive": config.LLM_KEEP_ALIVE,
        "options": _build_options(),
    }
    try:
        response = _get_client().post(
            f"{config.OLLAMA_BASE_URL}/api/chat",
            json=payload,
            timeout=config.LLM_TIMEOUT,
        )
        response.raise_for_status()
    except KeyboardInterrupt:
        raise LLMError("[interrupted]")
    except httpx.ConnectError:
        raise LLMError(
            f"Cannot connect to Ollama at {config.OLLAMA_BASE_URL}. "
            "Is Ollama running? Try: ollama serve"
        )
    except httpx.HTTPStatusError as e:
        raise LLMError(f"Ollama returned HTTP {e.response.status_code}: {e.response.text}")
    except httpx.TimeoutException:
        raise LLMError("Request to Ollama timed out.")

    data = response.json()
    _record_metrics(data)
    content = data.get("message", {}).get("content", "")
    if not content:
        raise LLMError(f"Empty response from model. Raw: {data}")
    return content


def chat_stream(messages: list[dict]) -> Iterator[str]:
    """
    Stream tokens from Ollama as they arrive.
    Yields string chunks. Raises LLMError on connection/HTTP failure.

    Uses a persistent httpx.Client with keep-alive connections and tracks
    both token counts and tok/s throughput metrics from the final chunk.
    """
    per_token_timeout = max(300.0, config.LLM_TIMEOUT)

    timeout = httpx.Timeout(
        connect=15.0,
        read=per_token_timeout,
        write=30.0,
        pool=15.0,
    )

    payload = {
        "model": config.OLLAMA_MODEL,
        "messages": messages,
        "stream": True,
        "keep_alive": config.LLM_KEEP_ALIVE,
        "options": _build_options(),
    }

    # Hard wall-clock deadline for the entire stream
    deadline = time.monotonic() + config.LLM_TIMEOUT

    try:
        with _get_client().stream(
            "POST",
            f"{config.OLLAMA_BASE_URL}/api/chat",
            json=payload,
            timeout=timeout,
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                # Hard deadline check — catches model that trickles tokens forever
                if time.monotonic() > deadline:
                    raise LLMError(
                        f"Request to Ollama timed out after {config.LLM_TIMEOUT:.0f}s "
                        "(wall-clock limit reached)."
                    )
                if not line:
                    continue
                try:
                    data = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                chunk = data.get("message", {}).get("content", "")
                if chunk:
                    yield chunk
                if data.get("done"):
                    _record_metrics(data)
                    break
    except KeyboardInterrupt:
        return  # stop iteration cleanly
    except httpx.ConnectError:
        raise LLMError(
            f"Cannot connect to Ollama at {config.OLLAMA_BASE_URL}. "
            "Is Ollama running? Try: ollama serve"
        )
    except httpx.HTTPStatusError as e:
        raise LLMError(f"Ollama returned HTTP {e.response.status_code}: {e.response.text}")
    except httpx.TimeoutException:
        raise LLMError(
            f"Ollama stopped responding (idle > {per_token_timeout:.0f}s). "
            "The model may be overloaded or the request too large."
        )


def unload_model() -> None:
    """
    Tell Ollama to evict the current model from memory.
    Called on clean exit so RAM is freed immediately.
    Silently ignores errors — best effort only.
    """
    try:
        _get_client().post(
            f"{config.OLLAMA_BASE_URL}/api/generate",
            json={"model": config.OLLAMA_MODEL, "keep_alive": 0},
            timeout=5.0,
        )
    except Exception:
        pass
    close_client()


def get_token_stats() -> dict:
    """
    Return current token usage and throughput stats.
    Uses real counts and eval durations from Ollama when available.
    """
    return {
        "last_prompt":      _last_prompt_tokens,
        "last_response":    _last_response_tokens,
        "last_prompt_tps":  round(_tokens_per_sec(_last_prompt_tokens, _last_prompt_eval_ns), 1),
        "last_eval_tps":    round(_tokens_per_sec(_last_response_tokens, _last_eval_ns), 1),
        "session_prompt":   _session_prompt_tokens,
        "session_response": _session_response_tokens,
        "session_total":    _session_prompt_tokens + _session_response_tokens,
        "session_prompt_tps": round(_tokens_per_sec(_session_prompt_tokens, _session_prompt_eval_ns), 1),
        "session_eval_tps":   round(_tokens_per_sec(_session_response_tokens, _session_eval_ns), 1),
    }


def reset_session_tokens() -> None:
    """Reset session-level token and throughput counters."""
    global _last_prompt_tokens, _last_response_tokens
    global _last_prompt_eval_ns, _last_eval_ns
    global _session_prompt_tokens, _session_response_tokens
    global _session_prompt_eval_ns, _session_eval_ns
    _last_prompt_tokens = 0
    _last_response_tokens = 0
    _last_prompt_eval_ns = 0
    _last_eval_ns = 0
    _session_prompt_tokens = 0
    _session_response_tokens = 0
    _session_prompt_eval_ns = 0
    _session_eval_ns = 0
