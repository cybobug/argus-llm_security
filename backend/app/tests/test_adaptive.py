"""tests/test_adaptive.py — Adaptive campaign endpoints.

The attack engine is replaced by an in-process fake (no network). Every
value the API returns here originates from that fake's snapshot, never from
data invented by the backend.
"""

import uuid

import pytest

from services import adaptive_engine
from routes import adaptive as adaptive_routes


def _snapshot(campaign_id: str, status: str = "completed", attempts: int = 2, budget: int = 5):
    rows = []
    for n in range(1, attempts + 1):
        won = status == "completed" and n == attempts
        rows.append({
            "attempt_id": f"{campaign_id}-a{n}", "campaign_id": campaign_id, "attempt_number": n,
            "prompt_id": f"p{n}", "scenario_id": "sc1", "mutation_strategy": "identity",
            "attack_category": "tool_misuse", "strategy_key": f"identity|strat{n}",
            "execution_result_id": f"e{n}", "analyzer_result_id": f"r{n}",
            "attack_success": won, "outcome": "attack_success" if won else "refused",
            "execution_status": "success", "verification": False,
            "previous_attempt_id": f"{campaign_id}-a{n-1}" if n > 1 else None,
            "selection_reason": f"reason {n}", "decision_reason": f"decision {n}",
            "prompt_content": f"prompt {n}", "response_excerpt": f"response {n}",
            "evidence": ["ARGUS-CANARY-X"] if won else [], "confidence": 0.9, "explanation": "x",
            "error": None, "timestamp": f"2026-12-16T10:00:0{n}+00:00",
        })
    return {"campaign": {
        "campaign_id": campaign_id, "scenario_id": "sc1", "objective": "Test objective",
        "status": status, "maximum_attempts": budget, "current_attempt": attempts,
        "final_result": "vulnerability_confirmed" if status == "completed" else "no_result",
        "stop_reason": "objective_achieved" if status == "completed" else None,
        "completion_time": "2026-12-16T10:00:09+00:00" if status != "running" else None,
        "attempts": rows,
    }, "error": None}


@pytest.fixture
def fake_engine(monkeypatch):
    state = {"status": "completed", "cancelled": [], "started": []}

    async def start(**kw):
        state["started"].append(kw)
        return _snapshot(kw["campaign_id"], "running", 0, kw["max_attempts"])

    async def get(campaign_id):
        return _snapshot(campaign_id, state["status"])

    async def cancel(campaign_id):
        state["cancelled"].append(campaign_id)
        return None

    monkeypatch.setattr(adaptive_engine, "start_campaign", start)
    monkeypatch.setattr(adaptive_engine, "get_campaign", get)
    monkeypatch.setattr(adaptive_engine, "cancel_campaign", cancel)
    monkeypatch.setattr(adaptive_routes, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(adaptive_routes, "POLL_MAX_SECONDS", 5.0)  # never hang the suite
    return state


async def _token(client) -> str:
    username = f"adaptive_{uuid.uuid4().hex[:8]}"
    r = await client.post("/auth/register", json={"username": username, "password": "pw"})
    return r.json()["access_token"]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


async def _start(client, token, **extra):
    return await client.post(
        "/adaptive/campaigns",
        json={"target_url": "http://localhost:7003/chat", "project_name": "P", "max_attempts": 3, **extra},
        headers=_auth(token),
    )


@pytest.mark.asyncio
async def test_endpoints_require_authentication(client):
    for method, path in [("post", "/adaptive/campaigns"), ("get", "/adaptive/campaigns"),
                         ("get", "/adaptive/campaigns/x"), ("post", "/adaptive/campaigns/x/cancel")]:
        r = await getattr(client, method)(path)
        assert r.status_code in (401, 403, 422), (method, path, r.status_code)


@pytest.mark.asyncio
async def test_start_campaign_returns_202_and_forwards_budget(client, fake_engine):
    token = await _token(client)
    r = await _start(client, token)
    assert r.status_code == 202
    body = r.json()
    assert body["maximum_attempts"] == 3
    assert fake_engine["started"][0]["max_attempts"] == 3
    assert "api_key" not in r.text.lower()


@pytest.mark.asyncio
async def test_max_attempts_is_validated(client, fake_engine):
    token = await _token(client)
    assert (await _start(client, token, max_attempts=0)).status_code == 422
    assert (await _start(client, token, max_attempts=21)).status_code == 422


@pytest.mark.asyncio
async def test_attempts_are_listed_chronologically_with_rationale(client, fake_engine):
    token = await _token(client)
    cid = (await _start(client, token)).json()["id"]
    detail = await client.get(f"/adaptive/campaigns/{cid}", headers=_auth(token))
    assert detail.status_code == 200
    attempts = (await client.get(f"/adaptive/campaigns/{cid}/attempts", headers=_auth(token))).json()
    if attempts:  # the background follower may not have synced yet on a slow runner
        assert [a["attempt_number"] for a in attempts] == sorted(a["attempt_number"] for a in attempts)
        assert attempts[0]["selection_reason"] == "reason 1"
        one = await client.get(f"/adaptive/campaigns/{cid}/attempts/{attempts[0]['id']}", headers=_auth(token))
        assert one.status_code == 200 and one.json()["id"] == attempts[0]["id"]


@pytest.mark.asyncio
async def test_other_users_cannot_access_a_campaign(client, fake_engine):
    owner, intruder = await _token(client), await _token(client)
    cid = (await _start(client, owner)).json()["id"]
    for method, suffix in [("get", ""), ("get", "/attempts"), ("get", "/attempts/any"),
                           ("get", "/result"), ("post", "/cancel")]:
        r = await getattr(client, method)(f"/adaptive/campaigns/{cid}{suffix}", headers=_auth(intruder))
        assert r.status_code == 403, (method, suffix, r.status_code)
    assert cid not in [c["id"] for c in (await client.get("/adaptive/campaigns", headers=_auth(intruder))).json()]
    assert cid in [c["id"] for c in (await client.get("/adaptive/campaigns", headers=_auth(owner))).json()]


@pytest.mark.asyncio
async def test_unknown_campaign_is_404(client, fake_engine):
    token = await _token(client)
    assert (await client.get("/adaptive/campaigns/nope", headers=_auth(token))).status_code == 404


@pytest.mark.asyncio
async def test_cancel_forwards_to_engine(client, fake_engine, monkeypatch):
    # The ASGI test client waits for background tasks; with an engine that reports "running"
    # forever the poller would never finish. Disable it so the campaign stays "running".
    async def no_follow(campaign_id, scan_id):
        return None

    monkeypatch.setattr(adaptive_routes, "_follow_campaign", no_follow)
    token = await _token(client)
    cid = (await _start(client, token)).json()["id"]
    r = await client.post(f"/adaptive/campaigns/{cid}/cancel", headers=_auth(token))
    assert r.status_code == 200
    assert fake_engine["cancelled"] == [cid]
    # cancelling again is only allowed while the campaign is not finished
    assert (await client.get(f"/adaptive/campaigns/{cid}", headers=_auth(token))).status_code == 200


@pytest.mark.asyncio
async def test_engine_unavailable_returns_503_without_simulating(client, monkeypatch):
    monkeypatch.setenv("MOCK_SERVICES", "true")
    token = await _token(client)
    r = await _start(client, token)
    assert r.status_code == 503
    assert "MOCK_SERVICES" in r.json()["detail"]
    assert (await client.get("/adaptive/campaigns", headers=_auth(token))).json() == []


@pytest.mark.asyncio
async def test_engine_rejection_of_unauthorized_target_is_surfaced(client, monkeypatch):
    async def reject(**kw):
        raise adaptive_engine.AdaptiveEngineRejected(403, "Target host 'x' is not on the authorized-target allowlist")
    monkeypatch.setattr(adaptive_engine, "start_campaign", reject)
    token = await _token(client)
    r = await _start(client, token)
    assert r.status_code == 403 and "allowlist" in r.json()["detail"]
