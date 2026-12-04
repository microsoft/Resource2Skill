"""OpenRouter-backed compatibility layer for ``google-genai``.

The resource->skill distillation pipeline (``core/analyzer.py``, the
``core/sources`` connectors, ``core/skill_store.py``, ``core/skill_wiki`` …)
is written against the Google GenAI SDK and reads ``GEMINI_API_KEY``. That
means the *creation* side of Resource2Skill speaks to a second provider even
though the chat/agent side can speak to Azure or OpenRouter.

When the OpenRouter gateway is enabled this module serves those ``google.genai``
calls through OpenRouter's OpenAI-compatible API, so the whole pipeline runs
through one gateway:

  * text prompts                       -> ``text`` parts
  * YouTube URLs / video file URIs     -> ``video_url`` parts (no download)
  * inline image/video bytes           -> data-URI ``image_url`` / ``video_url``
  * ``response_mime_type`` / schema    -> ``response_format`` (``.parsed``)
  * streaming                          -> chunked ``generate_content_stream``

Embeddings have no OpenRouter equivalent, so ``embed_content`` is served
**locally** (``fastembed`` when available, otherwise a deterministic hashing
fallback) — see ``_local_embed``.

Enable it by calling :func:`install` early (``cli.py`` does this right after
``load_dotenv``). It is a no-op unless OpenRouter is the configured provider
(``VWS_LLM_PROVIDER=openrouter`` or ``OPENROUTER_API_KEY`` set), so importing
it never changes Azure/Google behaviour.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import re
import sys
import time
import types as _pytypes
from typing import Any, Iterator

import requests

log = logging.getLogger("gemini_gateway")

_OPENROUTER_DEFAULT_BASE = "https://openrouter.ai/api/v1"
_DEFAULT_DISTILL_MODEL = "google/gemini-3.1-pro-preview"

# Requested Gemini model key -> OpenRouter slug. Unknown keys fall back to
# _default_model(); this keeps the analyzer's MODEL_POOL fallback meaningful
# for the models OpenRouter actually serves.
_MODEL_ALIASES = {
    "gemini-3.1-pro-preview": "google/gemini-3.1-pro-preview",
    "gemini-2.5-pro": "google/gemini-2.5-pro-preview",
    "gemini-2.5-pro-preview-03-25": "google/gemini-2.5-pro-preview",
    # The bulk collector defaults to gemini-2.5-flash; OpenRouter has no
    # gemini-2.5-flash, and the lite tier does not reliably follow the distiller
    # prompt, so map it to a capable flash model.
    "gemini-2.5-flash": "google/gemini-3.5-flash",
    "gemini-3-flash-preview": "google/gemini-3-flash-preview",
    "gemini-2.5-flash-lite": "google/gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview": "google/gemini-3.1-flash-lite-preview",
    "gemini-embedding-001": "local-embeddings",
}


# ---------------------------------------------------------------------------
# Provider selection / HTTP
# ---------------------------------------------------------------------------

def enabled() -> bool:
    """True when the distillation Gemini calls should go through OpenRouter."""
    forced = os.environ.get("VWS_LLM_PROVIDER", "").strip().lower()
    if forced == "openrouter":
        return True
    if forced in ("gemini", "google"):
        return False
    return bool(os.environ.get("OPENROUTER_API_KEY", "").strip())


def _base_url() -> str:
    return os.environ.get("OPENROUTER_BASE_URL", _OPENROUTER_DEFAULT_BASE).strip().rstrip("/")


def _headers() -> dict:
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise ValueError("OPENROUTER_API_KEY not set; cannot route google.genai via OpenRouter.")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {key}"}
    referer = os.environ.get("OPENROUTER_HTTP_REFERER", "").strip()
    title = os.environ.get("OPENROUTER_X_TITLE", "").strip()
    if referer:
        headers["HTTP-Referer"] = referer
    if title:
        headers["X-Title"] = title
    return headers


def _default_model() -> str:
    return os.environ.get("OPENROUTER_DISTILL_MODEL", "").strip() or _DEFAULT_DISTILL_MODEL


def _resolve_model(model: str | None) -> str:
    if not model:
        return _default_model()
    key = str(model).strip()
    if "/" in key:                       # already an OpenRouter id
        return key
    return _MODEL_ALIASES.get(key.lower(), _default_model())


# ---------------------------------------------------------------------------
# types shim (the subset google.genai callers use)
# ---------------------------------------------------------------------------

class FileData:
    def __init__(self, file_uri: str | None = None, mime_type: str | None = None, **_):
        self.file_uri = file_uri
        self.mime_type = mime_type


class InlineData:
    def __init__(self, data: Any = None, mime_type: str | None = None, **_):
        self.data = data
        self.mime_type = mime_type


class VideoMetadata:
    def __init__(self, start_offset: str | None = None, end_offset: str | None = None, **_):
        self.start_offset = start_offset
        self.end_offset = end_offset


class Part:
    def __init__(self, text: str | None = None, file_data: FileData | None = None,
                 video_metadata: VideoMetadata | None = None, inline_data: InlineData | None = None, **_):
        self.text = text
        self.file_data = file_data
        self.video_metadata = video_metadata
        self.inline_data = inline_data

    @classmethod
    def from_bytes(cls, *, data: Any, mime_type: str | None = None, **_):
        return cls(inline_data=InlineData(data=data, mime_type=mime_type))

    @classmethod
    def from_text(cls, *, text: str):
        return cls(text=text)

    @classmethod
    def from_uri(cls, *, file_uri: str, mime_type: str | None = None):
        return cls(file_data=FileData(file_uri=file_uri, mime_type=mime_type))


class Content:
    def __init__(self, parts: list | None = None, role: str | None = None, **_):
        self.parts = list(parts or [])
        self.role = role


class GenerateContentConfig:
    def __init__(self, response_mime_type: str | None = None, max_output_tokens: int | None = None,
                 system_instruction: Any = None, temperature: float | None = None,
                 response_schema: Any = None, **_):
        self.response_mime_type = response_mime_type
        self.max_output_tokens = max_output_tokens
        self.system_instruction = system_instruction
        self.temperature = temperature
        self.response_schema = response_schema


types = _pytypes.SimpleNamespace(
    FileData=FileData, InlineData=InlineData, VideoMetadata=VideoMetadata,
    Part=Part, Content=Content, GenerateContentConfig=GenerateContentConfig,
)


# ---------------------------------------------------------------------------
# Content translation
# ---------------------------------------------------------------------------

def _normalize_parts(contents: Any) -> list[Part]:
    if contents is None:
        return []
    if isinstance(contents, str):
        return [Part(text=contents)]
    if isinstance(contents, Part):
        return [contents]
    if isinstance(contents, Content):
        return list(contents.parts)
    if isinstance(contents, (list, tuple)):
        out: list[Part] = []
        for c in contents:
            if isinstance(c, str):
                out.append(Part(text=c))
            elif isinstance(c, Content):
                out.extend(c.parts)
            elif isinstance(c, Part):
                out.append(c)
            elif c is not None:
                out.append(Part(text=str(c)))
        return out
    return [Part(text=str(contents))]


def _content_part_to_openrouter(part: Part) -> dict | None:
    if part.text is not None:
        return {"type": "text", "text": part.text}
    if part.inline_data is not None:
        data = part.inline_data.data
        mime = part.inline_data.mime_type or ""
        b64 = base64.b64encode(data).decode("ascii") if isinstance(data, (bytes, bytearray)) else str(data)
        uri = f"data:{mime};base64,{b64}"
        if mime.startswith("video"):
            return {"type": "video_url", "video_url": {"url": uri}}
        return {"type": "image_url", "image_url": {"url": uri}}
    if part.file_data is not None:
        uri = part.file_data.file_uri or ""
        mime = part.file_data.mime_type or ""
        if part.video_metadata is not None:
            log.debug("VideoMetadata offsets are not forwarded through OpenRouter")
        if mime.startswith("audio"):
            return {"type": "input_audio", "input_audio": {"url": uri}}
        # YouTube URLs and video file URIs both go through video_url.
        return {"type": "video_url", "video_url": {"url": uri}}
    return None


def _system_text(system_instruction: Any) -> str | None:
    if system_instruction is None:
        return None
    if isinstance(system_instruction, str):
        return system_instruction
    if isinstance(system_instruction, Part):
        return system_instruction.text
    if isinstance(system_instruction, Content):
        return "\n".join(p.text for p in system_instruction.parts if getattr(p, "text", None))
    return str(system_instruction)


def _response_format(config: GenerateContentConfig | None) -> tuple[dict | None, Any]:
    """Return (response_format, schema_model) for OpenRouter."""
    if config is None:
        return None, None
    schema = config.response_schema
    if schema is not None:
        if hasattr(schema, "model_json_schema"):
            js = schema.model_json_schema()
            name = getattr(schema, "__name__", "response")
        elif isinstance(schema, dict):
            js, name = schema, "response"
        else:
            return None, None
        return {"type": "json_schema",
                "json_schema": {"name": name, "schema": js, "strict": False}}, schema
    if config.response_mime_type == "application/json":
        return {"type": "json_object"}, None
    return None, None


def _build_messages(contents: Any, config: GenerateContentConfig | None) -> list[dict]:
    sys_text = _system_text(config.system_instruction) if config else None
    parts = _normalize_parts(contents)
    user_content = []
    for p in parts:
        op = _content_part_to_openrouter(p)
        if op is not None:
            user_content.append(op)
    if not user_content:
        user_content = [{"type": "text", "text": ""}]
    messages: list[dict] = []
    if sys_text:
        messages.append({"role": "system", "content": sys_text})
    messages.append({"role": "user", "content": user_content})
    return messages


class _Response:
    def __init__(self, text: str, parsed: Any = None):
        self.text = text
        self.parsed = parsed


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class _Models:
    def __init__(self, client: "Client"):
        self._client = client

    def generate_content(self, *, model: str, contents: Any, config: GenerateContentConfig | None = None) -> _Response:
        return self._client._generate(model, contents, config)

    def generate_content_stream(self, *, model: str, contents: Any,
                                config: GenerateContentConfig | None = None) -> Iterator[_Response]:
        return self._client._generate_stream(model, contents, config)

    def embed_content(self, *, model: str | None = None, contents: Any, **_):
        return _embed(contents)


class Client:
    def __init__(self, api_key: str | None = None, http_options: Any = None, **_):
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY")
        base = _base_url()
        if isinstance(http_options, dict) and http_options.get("base_url"):
            base = str(http_options["base_url"]).rstrip("/")
        self._base = base
        self.models = _Models(self)

    # -- payload / request helpers -----------------------------------------

    def _payload(self, model: str, contents: Any, config: GenerateContentConfig | None) -> dict:
        payload: dict[str, Any] = {"model": _resolve_model(model),
                                   "messages": _build_messages(contents, config)}
        if config is not None:
            if config.max_output_tokens:
                payload["max_tokens"] = int(config.max_output_tokens)
            if config.temperature is not None:
                payload["temperature"] = config.temperature
        fmt, _schema = _response_format(config)
        if fmt is not None:
            payload["response_format"] = fmt
        return payload

    def _post(self, payload: dict, *, timeout: int = 300, max_retries: int = 4) -> dict:
        url = f"{self._base}/chat/completions"
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key or ''}"}
        if not (self.api_key or "").strip():
            raise ValueError("OPENROUTER_API_KEY not set; cannot route google.genai via OpenRouter.")
        referer = os.environ.get("OPENROUTER_HTTP_REFERER", "").strip()
        title = os.environ.get("OPENROUTER_X_TITLE", "").strip()
        if referer:
            headers["HTTP-Referer"] = referer
        if title:
            headers["X-Title"] = title

        last_error = ""
        for attempt in range(1, max_retries + 1):
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if "error" in data and not data.get("choices"):
                    raise RuntimeError(f"OpenRouter error: {str(data['error'])[:400]}")
                return data
            body = resp.text[:300]
            # Model not available -> retry once with the default distill model.
            if resp.status_code in (400, 404) and payload.get("model") != _default_model():
                log.warning("OpenRouter rejected model %s (%s); retrying with %s",
                            payload.get("model"), body, _default_model())
                payload = dict(payload, model=_default_model())
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}: {body}"
                log.warning("OpenRouter %d (attempt %d/%d), retrying...", resp.status_code, attempt, max_retries)
                time.sleep(min(2 ** attempt, 30))
                continue
            raise RuntimeError(f"OpenRouter HTTP {resp.status_code}: {body}")
        raise RuntimeError(f"OpenRouter exhausted retries: {last_error}")

    def _generate(self, model: str, contents: Any, config: GenerateContentConfig | None) -> _Response:
        payload = self._payload(model, contents, config)
        data = self._post(payload)
        text = (data["choices"][0]["message"].get("content") or "")
        parsed = None
        _fmt, schema = _response_format(config)
        if schema is not None and hasattr(schema, "model_validate"):
            try:
                parsed = schema.model_validate(json.loads(text))
            except Exception as e:  # noqa: BLE001
                log.warning("schema parse failed: %s", e)
        return _Response(text, parsed)

    def _generate_stream(self, model: str, contents: Any,
                         config: GenerateContentConfig | None) -> Iterator[_Response]:
        payload = self._payload(model, contents, config)
        payload["stream"] = True
        url = f"{self._base}/chat/completions"
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key or ''}"}
        with requests.post(url, headers=headers, json=payload, timeout=300, stream=True) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    delta = json.loads(chunk)["choices"][0]["delta"]
                except Exception:  # noqa: BLE001
                    continue
                piece = delta.get("content") or ""
                if piece:
                    yield _Response(piece)


# ---------------------------------------------------------------------------
# Local embeddings (OpenRouter has no embeddings endpoint)
# ---------------------------------------------------------------------------

_EMBEDDER: Any = None
_EMBEDDER_READY = False
_FALLBACK_DIM = 384


def _hash_embed(texts: list[str]) -> list[list[float]]:
    vecs: list[list[float]] = []
    for t in texts:
        v = [0.0] * _FALLBACK_DIM
        for tok in re.findall(r"[a-z0-9]+", (t or "").lower()):
            for i in range(len(tok)):
                h = int(hashlib.md5(tok[i:i + 3].encode()).hexdigest(), 16)
                v[h % _FALLBACK_DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        vecs.append([x / norm for x in v])
    return vecs


def _get_embedder() -> Any:
    global _EMBEDDER, _EMBEDDER_READY
    if _EMBEDDER_READY:
        return _EMBEDDER
    _EMBEDDER_READY = True
    try:
        from fastembed import TextEmbedding  # type: ignore[import-untyped]
        _EMBEDDER = TextEmbedding(model_name=os.environ.get("VWS_EMBED_MODEL", "BAAI/bge-small-en-v1.5"))
        log.info("local embeddings: fastembed %s", os.environ.get("VWS_EMBED_MODEL", "BAAI/bge-small-en-v1.5"))
    except Exception as e:  # noqa: BLE001
        log.warning("fastembed unavailable (%s); falling back to hashing embeddings", e)
        _EMBEDDER = None
    return _EMBEDDER


def _local_embed(texts: list[str]) -> list[list[float]]:
    emb = _get_embedder()
    if emb is not None:
        try:
            return [[float(x) for x in vec] for vec in emb.embed(list(texts))]
        except Exception as e:  # noqa: BLE001
            log.warning("fastembed embed failed (%s); falling back to hashing embeddings", e)
    return _hash_embed(texts)


class _Embedding:
    def __init__(self, values: list[float]):
        self.values = values


class _EmbedResponse:
    def __init__(self, values: list[list[float]]):
        self.embeddings = [_Embedding(v) for v in values]


def _embed(contents: Any) -> _EmbedResponse:
    if isinstance(contents, str):
        texts = [contents]
    elif isinstance(contents, (list, tuple)):
        texts = [str(c) for c in contents]
    else:
        texts = [str(contents)]
    return _EmbedResponse(_local_embed(texts))


# ---------------------------------------------------------------------------
# Module installation
# ---------------------------------------------------------------------------

_MOD: Any = None


def _build_module() -> _pytypes.ModuleType:
    mod = _pytypes.ModuleType("google.genai")
    mod.Client = Client
    mod.types = types
    return mod


def install() -> bool:
    """Route ``google.genai`` through OpenRouter. Returns True if installed."""
    global _MOD
    if not enabled():
        return False
    if sys.modules.get("google.genai") is _MOD and _MOD is not None:
        return True
    _MOD = _build_module()
    sys.modules["google.genai"] = _MOD
    sys.modules["google.genai.types"] = types  # type: ignore[assignment]
    try:
        import google  # type: ignore[import-untyped]
        google.genai = _MOD  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    # The analyzer/connectors/classifier gate on GEMINI_API_KEY presence. Under
    # the OpenRouter gateway the GenAI SDK is shimmed, so let the OpenRouter key
    # satisfy that gate instead of requiring a second provider key.
    if not os.environ.get("GEMINI_API_KEY"):
        os.environ["GEMINI_API_KEY"] = os.environ.get("OPENROUTER_API_KEY", "")
    log.info("google.genai routed through OpenRouter gateway")
    return True
