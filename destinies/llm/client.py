"""OpenAI-compatible chat client with manual SSE streaming."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator, Iterator
from typing import Protocol, cast

import httpx

from destinies import __version__
from destinies.config import ProviderSpec
from destinies.llm.errors import (
    ProviderHTTPError,
    ProviderRefusalError,
    ProviderStreamError,
    ProviderTimeoutError,
)
from destinies.llm.types import (
    ChatMessage,
    ChatRequest,
    ReasoningDelta,
    StreamEvent,
    TextDelta,
    TokenUsage,
    UsageReport,
)

_DONE = "[DONE]"
_MAX_ERROR_BODY = 300
_WRITE_TIMEOUT_SECONDS = 30.0
_MAX_CATALOG_BYTES = 5_000_000
_MAX_CATALOG_PAGES = 20
_CLOUDFLARE_PAGE_SIZE = 100
# catalog ids that are speech, image, embedding or safety models, never story narrators
_NON_CHAT_MODEL = re.compile(
    r"whisper|tts|transcribe|embed|guard|safeguard|orpheus|imagen|image|veo|lyria|"
    r"banana|robotics|live|audio|aqa|computer-use",
    re.IGNORECASE,
)


class LlmClient(Protocol):
    def stream_chat(
        self, spec: ProviderSpec, model: str, request: ChatRequest
    ) -> AsyncGenerator[StreamEvent, None]: ...

    async def probe(self, spec: ProviderSpec, model: str) -> None: ...


class OpenAICompatibleClient:
    def __init__(
        self,
        *,
        connect_timeout: float = 10.0,
        read_timeout: float = 120.0,
        total_timeout: float = 180.0,
        probe_timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._total_timeout = total_timeout
        self._probe_timeout = probe_timeout
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=connect_timeout,
                read=read_timeout,
                write=_WRITE_TIMEOUT_SECONDS,
                pool=connect_timeout,
            ),
            transport=transport,
            headers={"User-Agent": f"Destinies/{__version__}"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def stream_chat(
        self, spec: ProviderSpec, model: str, request: ChatRequest
    ) -> AsyncGenerator[StreamEvent, None]:
        url = f"{spec.base_url.rstrip('/')}/chat/completions"
        received_text = False
        try:
            async with asyncio.timeout(self._total_timeout):
                async with self._client.stream(
                    "POST",
                    url,
                    json=_request_body(model, request, spec),
                    headers=_auth_headers(spec),
                ) as response:
                    if response.status_code >= 400:
                        raw = await response.aread()
                        raise _http_error(spec.name, response, raw)
                    async for line in response.aiter_lines():
                        payload = _sse_data(line)
                        if payload is None or not payload:
                            continue
                        if payload == _DONE:
                            break
                        for event in _parse_payload(spec.name, payload):
                            if isinstance(event, TextDelta):
                                received_text = True
                            yield event
        except TimeoutError as exc:
            raise ProviderTimeoutError(
                spec.name, f"stream exceeded {self._total_timeout:.0f}s"
            ) from exc
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(spec.name, "request timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderStreamError(spec.name, f"connection failed: {exc}") from exc

        if not received_text:
            raise ProviderStreamError(spec.name, "provider returned no text")

    async def probe(self, spec: ProviderSpec, model: str) -> None:
        try:
            async with asyncio.timeout(self._probe_timeout):
                if spec.supports_models_endpoint:
                    response = await self._client.get(
                        f"{spec.base_url.rstrip('/')}/models",
                        headers=_auth_headers(spec),
                    )
                    if response.status_code >= 400:
                        raise _http_error(spec.name, response, response.content)
                    _ensure_model_listed(spec.name, response.content, model)
                    return
                request = ChatRequest(
                    messages=(ChatMessage(role="user", content="ping"),),
                    temperature=0.0,
                    max_tokens=1,
                )
                stream = self.stream_chat(spec, model, request)
                try:
                    await anext(stream)
                except StopAsyncIteration as exc:
                    raise ProviderStreamError(spec.name, "probe returned no response") from exc
                finally:
                    await stream.aclose()
        except TimeoutError as exc:
            raise ProviderTimeoutError(spec.name, "probe timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderStreamError(spec.name, f"probe failed: {exc}") from exc

    async def list_models(self, spec: ProviderSpec) -> tuple[str, ...]:
        """Fetch chat-capable catalog entries, limiting response size and elapsed time."""
        url = spec.model_list_url or f"{spec.base_url.rstrip('/')}/models"
        # openrouter's catalog is public; sending the key there would only widen its exposure
        headers = {} if spec.name == "openrouter" else _auth_headers(spec)
        model_ids: list[str] = []
        total_bytes = 0
        page_count = _MAX_CATALOG_PAGES if spec.name == "cloudflare" else 1
        try:
            async with asyncio.timeout(self._probe_timeout):
                for page in range(1, page_count + 1):
                    params = {"page": page} if spec.name == "cloudflare" else None
                    async with self._client.stream(
                        "GET", url, headers=headers, params=params
                    ) as response:
                        if response.status_code >= 400:
                            raise ProviderHTTPError(
                                spec.name, response.status_code, "model catalog request failed"
                            )
                        raw = await _read_bounded(
                            response, _MAX_CATALOG_BYTES - total_bytes, spec.name
                        )
                    total_bytes += len(raw)
                    page_ids = _parse_catalog_models(spec.name, raw)
                    model_ids.extend(page_ids)
                    if spec.name != "cloudflare" or len(page_ids) < _CLOUDFLARE_PAGE_SIZE:
                        break
        except TimeoutError as exc:
            raise ProviderTimeoutError(spec.name, "model catalog request timed out") from exc
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(spec.name, "model catalog request timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderStreamError(spec.name, f"model catalog request failed: {exc}") from exc
        return tuple(dict.fromkeys(model_ids))


_CORE_FIELDS = frozenset(
    {"model", "messages", "stream", "temperature", "max_tokens", "stream_options"}
)


def _request_body(model: str, request: ChatRequest, spec: ProviderSpec) -> dict[str, object]:
    body: dict[str, object] = {
        key: value for key, value in spec.extra_body.items() if key not in _CORE_FIELDS
    }
    body.update(
        {
            "model": model,
            "messages": [
                {"role": message.role, "content": message.content} for message in request.messages
            ],
            "stream": True,
            "temperature": request.temperature,
        }
    )
    if request.max_tokens is not None:
        body["max_tokens"] = request.max_tokens
    else:
        body.pop("max_tokens", None)
    if spec.include_usage:
        body["stream_options"] = {"include_usage": True}
    else:
        body.pop("stream_options", None)
    return body


def _auth_headers(spec: ProviderSpec) -> dict[str, str]:
    if spec.api_key is None:
        return {}
    return {"Authorization": f"Bearer {spec.api_key.get_secret_value()}"}


def _ensure_model_listed(provider: str, raw: bytes, model: str) -> None:
    try:
        document: object = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ProviderStreamError(provider, f"malformed /models response: {exc}") from exc
    ids = _listed_model_ids(document)
    if ids is None:
        return
    wanted = model.removeprefix("models/")
    if wanted in ids or model in ids:
        return
    raise ProviderStreamError(provider, f"model {model!r} is not in the provider's model list")


def _listed_model_ids(document: object) -> set[str] | None:
    if not isinstance(document, dict):
        return None
    data = cast("dict[str, object]", document).get("data")
    if data is None:
        return None
    if not isinstance(data, list):
        return None
    ids: set[str] = set()
    for item in cast("list[object]", data):
        if isinstance(item, dict):
            identifier = cast("dict[str, object]", item).get("id")
            if isinstance(identifier, str):
                ids.add(identifier.removeprefix("models/"))
    return ids


def _sse_data(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith(":") or not stripped.startswith("data:"):
        return None
    return stripped[len("data:") :].strip()


def _parse_payload(provider: str, payload: str) -> Iterator[StreamEvent]:
    try:
        raw: object = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ProviderStreamError(provider, f"malformed stream chunk: {exc.msg}") from exc
    document = _as_mapping(raw)
    if document is None:
        raise ProviderStreamError(provider, "stream chunk is not a JSON object")

    error = document.get("error")
    if error is not None:
        raise ProviderStreamError(provider, _stream_error_message(error))

    choices = _as_list(document.get("choices"))
    if choices:
        first = _as_mapping(choices[0])
        if first is not None:
            refusal = first.get("refusal")
            if isinstance(refusal, str) and refusal:
                raise ProviderRefusalError(provider, refusal[:_MAX_ERROR_BODY])
            delta = _as_mapping(first.get("delta"))
            if delta is not None:
                inner_refusal = delta.get("refusal")
                if isinstance(inner_refusal, str) and inner_refusal:
                    raise ProviderRefusalError(provider, inner_refusal[:_MAX_ERROR_BODY])
                for key in ("reasoning", "reasoning_content"):
                    reasoning = delta.get(key)
                    if isinstance(reasoning, str) and reasoning:
                        yield ReasoningDelta()
                        break
                content = delta.get("content")
                if isinstance(content, str) and content:
                    yield TextDelta(content)

    usage = _as_mapping(document.get("usage"))
    if usage is not None:
        yield UsageReport(
            TokenUsage(
                prompt_tokens=_optional_int(usage.get("prompt_tokens")),
                completion_tokens=_optional_int(usage.get("completion_tokens")),
                total_tokens=_optional_int(usage.get("total_tokens")),
            )
        )


async def _read_bounded(response: httpx.Response, remaining_bytes: int, provider: str) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > remaining_bytes:
            raise ProviderStreamError(provider, "model catalog exceeded the 5 MB limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_catalog_models(provider: str, raw: bytes) -> tuple[str, ...]:
    try:
        document: object = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ProviderStreamError(provider, "malformed model catalog response") from exc
    root = _as_mapping(document)
    if root is None:
        raise ProviderStreamError(provider, "model catalog response is not an object")
    items = root.get("result") if provider == "cloudflare" else root.get("data")
    if not isinstance(items, list):
        raise ProviderStreamError(provider, "model catalog response has no model list")

    identifiers: list[str] = []
    for raw_item in cast("list[object]", items):
        item = _as_mapping(raw_item)
        if item is None or not _is_chat_catalog_item(provider, item):
            continue
        identifier = item.get("name") if provider == "cloudflare" else item.get("id")
        if isinstance(identifier, str) and identifier and not _NON_CHAT_MODEL.search(identifier):
            identifiers.append(identifier.removeprefix("models/"))
    return tuple(identifiers)


def _is_chat_catalog_item(provider: str, item: dict[str, object]) -> bool:
    if provider == "cloudflare":
        task = item.get("task")
        return isinstance(task, str) and task.casefold() == "text generation"
    if provider == "openrouter":
        identifier = item.get("id")
        architecture = _as_mapping(item.get("architecture"))
        return (
            isinstance(identifier, str)
            and identifier.endswith(":free")
            and architecture is not None
            and _has_text_output(architecture)
        )
    methods = item.get("supportedGenerationMethods")
    if isinstance(methods, list):
        return "generateContent" in methods
    task = item.get("task")
    if isinstance(task, str):
        return task.casefold() == "text generation"
    return True


def _has_text_output(architecture: dict[str, object]) -> bool:
    modalities = architecture.get("output_modalities")
    if isinstance(modalities, list):
        return any(
            isinstance(item, str) and item.casefold() == "text"
            for item in cast("list[object]", modalities)
        )
    modality = architecture.get("modality")
    return isinstance(modality, str) and "text" in modality.split("->")[-1].casefold()


def _stream_error_message(error: object) -> str:
    if isinstance(error, str):
        return error[:_MAX_ERROR_BODY]
    mapping = _as_mapping(error)
    if mapping is not None:
        message = mapping.get("message")
        if isinstance(message, str) and message:
            return message[:_MAX_ERROR_BODY]
    return str(error)[:_MAX_ERROR_BODY]


def _as_mapping(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return cast("dict[str, object]", value)


def _as_list(value: object) -> list[object] | None:
    if not isinstance(value, list):
        return None
    return cast("list[object]", value)


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _http_error(provider: str, response: httpx.Response, raw: bytes) -> ProviderHTTPError:
    retry_after: float | None = None
    header = response.headers.get("retry-after")
    if header is not None:
        try:
            retry_after = float(header)
        except ValueError:
            retry_after = None
    body = raw[:_MAX_ERROR_BODY].decode("utf-8", "replace").strip()
    return ProviderHTTPError(
        provider=provider,
        status=response.status_code,
        message=body or response.reason_phrase,
        retry_after=retry_after,
    )
