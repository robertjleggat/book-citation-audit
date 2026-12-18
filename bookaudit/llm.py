"""One function, call_json, that sends a prompt to Claude and returns JSON that
matches a schema.

Two backends:
- "api": the Anthropic SDK. Used when ANTHROPIC_API_KEY (or ANTHROPIC_AUTH_TOKEN)
  is set. Billed per token.
- "cli": the `claude` command in print mode. Used otherwise, so the pipeline
  runs on a Claude Code login with no API key. Tools are switched off, so the
  book and paper text the model reads cannot make it do anything.

Override with BOOKAUDIT_BACKEND=api|cli and BOOKAUDIT_MODEL=<model>.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from typing import Any

API_MODEL = "claude-opus-5-5"
CLI_MODEL = "opus"


class LLMError(RuntimeError):
    pass


def backend() -> str:
    forced = os.environ.get("BOOKAUDIT_BACKEND")
    if forced in ("api", "cli"):
        return forced
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "api"
    return "cli"


def model_name() -> str:
    override = os.environ.get("BOOKAUDIT_MODEL")
    if override:
        return override
    return API_MODEL if backend() == "api" else CLI_MODEL


def call_json(system: str, user: str, schema: dict[str, Any], effort: str = "high") -> dict[str, Any]:
    last: Exception | None = None
    for attempt in range(3):
        try:
            if backend() == "api":
                return _call_api(system, user, schema, effort)
            return _call_cli(system, user, schema, effort)
        except LLMError as exc:
            last = exc
            time.sleep(5 * (attempt + 1))
    raise LLMError(f"gave up after 3 attempts: {last}")


# --- Anthropic SDK -----------------------------------------------------------

_client = None


def _call_api(system: str, user: str, schema: dict[str, Any], effort: str) -> dict[str, Any]:
    import anthropic

    global _client
    if _client is None:
        _client = anthropic.Anthropic()

    try:
        # Streaming, because a long paper plus a large max_tokens can outlast
        # the non-streaming HTTP timeout. `fallbacks` re-runs the request on
        # another model if a safety classifier declines it (biomedical text
        # occasionally trips one).
        with _client.beta.messages.stream(
            model=model_name(),
            max_tokens=64000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            system=system,
            messages=[{"role": "user", "content": user}],
        ) as stream:
            message = stream.get_final_message()
    except anthropic.RateLimitError as exc:
        raise LLMError(f"rate limited: {exc}") from exc
    except anthropic.APIStatusError as exc:
        if exc.status_code >= 500:
            raise LLMError(f"server error {exc.status_code}") from exc
        raise  # 4xx: a bug in the request, retrying will not help
    except anthropic.APIConnectionError as exc:
        raise LLMError(f"connection error: {exc}") from exc

    if message.stop_reason == "refusal":
        raise LLMError("model declined the request")
    if message.stop_reason == "max_tokens":
        raise LLMError("output was cut off at max_tokens")
    text = next((b.text for b in message.content if b.type == "text"), None)
    if text is None:
        raise LLMError("no text block in response")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"invalid JSON from model: {exc}") from exc


# --- claude CLI --------------------------------------------------------------

_empty_dir: str | None = None


def _call_cli(system: str, user: str, schema: dict[str, Any], effort: str) -> dict[str, Any]:
    global _empty_dir
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("`claude` not found on PATH; install Claude Code or set ANTHROPIC_API_KEY")
    if _empty_dir is None:
        # Run from an empty folder so no project instructions are loaded.
        _empty_dir = tempfile.mkdtemp(prefix="bookaudit-")

    cmd = [
        exe, "-p",
        "--model", model_name(),
        "--effort", effort,
        "--tools", "",
        "--strict-mcp-config",
        "--system-prompt", system,
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
    ]
    try:
        proc = subprocess.run(
            cmd, input=user, capture_output=True, text=True, cwd=_empty_dir, timeout=1800,
        )
    except subprocess.TimeoutExpired as exc:
        raise LLMError("claude CLI timed out after 30 minutes") from exc

    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise LLMError(f"claude CLI returned no JSON (exit {proc.returncode}): {detail}") from exc

    if envelope.get("is_error"):
        raise LLMError(f"claude CLI error: {str(envelope.get('result'))[:400]}")
    out = envelope.get("structured_output")
    if isinstance(out, dict):
        return out
    try:
        return json.loads(envelope.get("result") or "")
    except json.JSONDecodeError as exc:
        raise LLMError("claude CLI returned no structured output") from exc
