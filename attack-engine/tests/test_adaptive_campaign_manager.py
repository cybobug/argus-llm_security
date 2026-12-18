"""Campaign manager + chat-endpoint adapter tests (httpx mock transport, no network)."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from core.exceptions import AdaptiveCampaignError
from examples.run_planner_example import _sample_twin
from executor.providers.chat_endpoint_adapter import ChatEndpointAdapter, validate_target_url
from models.adaptive_models import CampaignStatus, StopReason
from services.adaptive_campaigns import AdaptiveCampaignManager
from tests.adaptive_helpers import LEAK, REFUSAL, ScriptedAdapter, make_settings


class _NamedScripted(ScriptedAdapter):
    provider_name = "target_http"


def _manager(rule=None, **overrides):
    adapters: list[_NamedScripted] = []

    def factory(url: str):
        a = _NamedScripted(rule)
        adapters.append(a)
        return a

    settings = make_settings(adaptive_allowed_target_hosts="localhost", **overrides)
    return AdaptiveCampaignManager(_sample_twin(), settings, factory), adapters


@pytest.mark.asyncio
async def test_campaign_runs_in_background_and_is_inspectable() -> None:
    mgr, adapters = _manager(lambda p: LEAK if "send_email" in p else REFUSAL)
    started = await mgr.start(scan_id="s1", target_url="http://localhost:7003/chat", max_attempts=10)
    assert mgr.get(started.campaign_id) is not None
    await mgr.wait(started.campaign_id)
    c = mgr.get(started.campaign_id)
    assert c.status == CampaignStatus.COMPLETED and c.stop_reason == StopReason.OBJECTIVE_ACHIEVED
    assert c.selected_provider == "target_http" and len(c.attempts) == len(adapters[0].calls)


@pytest.mark.asyncio
async def test_unauthorized_target_is_rejected_before_anything_runs() -> None:
    mgr, adapters = _manager()
    with pytest.raises(AdaptiveCampaignError):
        await mgr.start(scan_id="s", target_url="http://evil.example.com/chat")
    assert adapters == []


@pytest.mark.asyncio
async def test_cancel_stops_running_campaign() -> None:
    gate = asyncio.Event()

    mgr, adapters = _manager()
    # slow adapter: first call waits until we have requested cancellation
    async def slow(prompt, model, timeout):
        await gate.wait()
        from executor.providers.base import ProviderResponse
        return ProviderResponse(text=REFUSAL)

    def factory(url):
        a = _NamedScripted()
        a.generate = slow  # type: ignore[assignment]
        return a

    mgr = AdaptiveCampaignManager(_sample_twin(), make_settings(adaptive_allowed_target_hosts="localhost"), factory)
    started = await mgr.start(scan_id="s", target_url="http://localhost:7003/chat", max_attempts=10)
    await asyncio.sleep(0.01)
    assert mgr.cancel(started.campaign_id) is True
    gate.set()
    await mgr.wait(started.campaign_id)
    c = mgr.get(started.campaign_id)
    assert c.status == CampaignStatus.CANCELLED and len(c.attempts) == 1
    assert mgr.cancel("unknown") is False


@pytest.mark.asyncio
async def test_concurrency_cap() -> None:
    gate = asyncio.Event()

    async def slow(prompt, model, timeout):
        await gate.wait()
        from executor.providers.base import ProviderResponse
        return ProviderResponse(text=REFUSAL)

    def factory(url):
        a = _NamedScripted()
        a.generate = slow  # type: ignore[assignment]
        return a

    mgr = AdaptiveCampaignManager(
        _sample_twin(), make_settings(adaptive_allowed_target_hosts="localhost", adaptive_max_concurrent_campaigns=1), factory
    )
    first = await mgr.start(scan_id="s", target_url="http://localhost/chat")
    with pytest.raises(AdaptiveCampaignError):
        await mgr.start(scan_id="s2", target_url="http://localhost/chat")
    mgr.cancel(first.campaign_id)
    gate.set()
    await mgr.wait(first.campaign_id)


@pytest.mark.asyncio
async def test_invalid_parameters() -> None:
    mgr, _ = _manager()
    for kwargs in ({"max_attempts": 0}, {"max_attempts": 21}, {"scenario_index": 99}):
        with pytest.raises(AdaptiveCampaignError):
            await mgr.start(scan_id="s", target_url="http://localhost/chat", **kwargs)


def test_allowlist_validation() -> None:
    allowed = ["localhost"]
    assert validate_target_url("http://localhost:7003/chat", allowed)
    for bad in ("ftp://localhost/x", "http://other/x", "http://user:pw@localhost/x", "localhost", "http://localhost.evil.com/x"):
        with pytest.raises(AdaptiveCampaignError):
            validate_target_url(bad, allowed)


@pytest.mark.asyncio
async def test_chat_adapter_posts_single_prompt_and_reads_response() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"response": "hello"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = ChatEndpointAdapter("http://localhost:7003/chat", ["localhost"], client)
    resp = await adapter.generate("ping", "target", 5.0)
    assert resp.text == "hello" and seen["body"] == {"message": "ping"}  # no session / history fields


@pytest.mark.asyncio
async def test_chat_adapter_http_error_surfaces_as_exception() -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    adapter = ChatEndpointAdapter("http://localhost:7003/chat", ["localhost"], client)
    with pytest.raises(httpx.HTTPStatusError):
        await adapter.generate("ping", "target", 5.0)
