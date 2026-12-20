"""Optional adapter for non-streaming OpenAI-compatible chat completions."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from .core import Code, ProviderFailure, _parse_object


def _retry_after(value: str | None) -> float:
    if not value or len(value) > 128:
        return 1.0
    if value.isascii() and value.isdigit():
        return float(min(int(value), 86_400))
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            return 1.0
        return min(86_400.0, max(0.0, (date - datetime.now(timezone.utc)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return 1.0


@dataclass(frozen=True, slots=True)
class ChatEndpoint:
    client: httpx.AsyncClient = field(repr=False)
    url: str
    model: str
    api_key: str | None = field(default=None, repr=False)
    max_response_bytes: int = 262_144

    def __post_init__(self):
        target = urlsplit(self.url)
        local = target.hostname in {"127.0.0.1", "::1", "localhost"}
        if (
            not target.hostname or target.username or target.password or target.fragment or target.query
            or (target.scheme != "https" and not (target.scheme == "http" and local))
        ):
            raise ValueError("use HTTPS or an explicit loopback HTTP endpoint")
        if not self.model or type(self.max_response_bytes) is not int or self.max_response_bytes < 1:
            raise ValueError("model and a positive response size cap are required")

    async def __call__(self, prompt: str) -> str:
        headers = {"Accept-Encoding": "identity"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = {
            "model": self.model, "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"}, "stream": False,
        }
        try:
            async with self.client.stream(
                "POST", self.url, headers=headers, json=request, follow_redirects=False
            ) as response:
                status = response.status_code
                if status == 429:
                    raise ProviderFailure(Code.RATE_LIMIT, retry_after=_retry_after(response.headers.get("retry-after")))
                if status in (408, 502, 503, 504, 500):
                    raise ProviderFailure(Code.UNAVAILABLE)
                if status != 200:
                    raise ProviderFailure(Code.DENIED)
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ProviderFailure(Code.INVALID)
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    if len(body) + len(chunk) > self.max_response_bytes:
                        raise ProviderFailure(Code.INVALID)
                    body.extend(chunk)
        except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError):
            raise ProviderFailure(Code.UNAVAILABLE) from None

        try:
            envelope = _parse_object(body.decode("utf-8"), self.max_response_bytes)
            if envelope is None:
                raise ProviderFailure(Code.INVALID)
            choices = envelope["choices"]
            if len(choices) != 1:
                raise ProviderFailure(Code.INVALID)
            choice = choices[0]
            message = choice["message"]
            if message.get("refusal") or choice["finish_reason"] == "content_filter":
                raise ProviderFailure(Code.REFUSED)
            if message.get("tool_calls") or message.get("function_call"):
                raise ProviderFailure(Code.DENIED)
            if choice["finish_reason"] != "stop":
                raise ProviderFailure(Code.INVALID)
            content = message["content"]
            if not isinstance(content, str):
                raise ProviderFailure(Code.INVALID)
            return content
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            raise ProviderFailure(Code.INVALID) from None
