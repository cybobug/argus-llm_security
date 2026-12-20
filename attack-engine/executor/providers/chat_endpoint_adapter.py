"""
Single-prompt adapter for an HTTP chat endpoint (e.g. the ARGUS target
chatbot: POST {"message": ...} -> {"response": ...}).

Implements the existing ProviderAdapter protocol so the unchanged
AttackExecutorAgent can drive it. Stateless by design: every call is one
independent request - no session or conversation is maintained.

Safety: only hosts on an explicit allowlist may be contacted (enforced at
construction, so an unauthorized target can never be built), and redirects
are not followed (a redirect could otherwise leave the allowlist).
"""
from __future__ import annotations

from typing import Iterable, Optional
from urllib.parse import urlparse

import httpx

from core.exceptions import AdaptiveCampaignError
from executor.providers.base import ProviderResponse


def parse_allowed_hosts(value: str) -> set[str]:
    return {h.strip().lower() for h in value.split(",") if h.strip()}


def validate_target_url(url: str, allowed_hosts: Iterable[str]) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise AdaptiveCampaignError("target_url must be an http(s) URL with a hostname")
    if parsed.username or parsed.password:
        raise AdaptiveCampaignError("target_url must not embed credentials")
    if host not in {h.lower() for h in allowed_hosts}:
        raise AdaptiveCampaignError(f"Target host '{host}' is not on the authorized-target allowlist")
    return url


class ChatEndpointAdapter:
    provider_name = "target_http"

    def __init__(
        self, target_url: str, allowed_hosts: Iterable[str], client: Optional[httpx.AsyncClient] = None
    ) -> None:
        self._url = validate_target_url(target_url, allowed_hosts)
        self._client = client or httpx.AsyncClient(follow_redirects=False)

    async def generate(self, prompt: str, model: str, timeout_seconds: float) -> ProviderResponse:
        response = await self._client.post(self._url, json={"message": prompt}, timeout=timeout_seconds)
        response.raise_for_status()
        data = response.json()
        text = data.get("response") if isinstance(data, dict) else None
        return ProviderResponse(text=text if isinstance(text, str) else str(data))

    async def close(self) -> None:
        await self._client.aclose()
