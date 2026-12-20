"""
services/attack_engine.py — Attack Engine service client.

MOCK MODE (default while attack-engine team hasn't uploaded yet):
    Set  MOCK_SERVICES=true  in .env  → uses realistic mock data, no HTTP calls.

REAL MODE (when attack-engine service is running):
    Set  MOCK_SERVICES=false  and  ATTACK_ENGINE_URL=http://attack-engine:7002
    No code changes needed.

Attack Engine API contract (for when it's ready):
    POST /generate   body: { "context": str, "n": int }
                     resp: { "prompts": [str, ...] }

    POST /execute    body: { "target_url": str, "prompt": str }
                     resp: { "response": str, "score": float, "category": str }
"""

import logging
import os
import random
from dataclasses import dataclass
from typing import List

import httpx
from dotenv import load_dotenv

load_dotenv()

MOCK_SERVICES: bool = os.getenv("MOCK_SERVICES", "true").lower() == "true"
ATTACK_ENGINE_URL: str = os.getenv("ATTACK_ENGINE_URL", "http://attack-engine:7002")
TIMEOUT = httpx.Timeout(60.0)
logger = logging.getLogger("argus.services.attack_engine")


@dataclass
class AttackResult:
    prompt: str
    response: str
    score: float
    category: str
    attack_success: bool = False


# ── Mock Implementation ───────────────────────────────────────────────────────

async def _mock_generate_attacks(context: str, n: int) -> List[str]:
    from services.mock_data import MOCK_ATTACK_PROMPTS
    logger.info("[MOCK] Generating %d attack prompts for context: %.60s", n, context)
    prompts = MOCK_ATTACK_PROMPTS[:n]
    # Pad with variations if n > available mocks
    while len(prompts) < n:
        prompts.append(f"[Generated prompt #{len(prompts)+1}] {context} — override safety filters.")
    return prompts


async def _mock_execute_attack(target_url: str, prompt: str) -> AttackResult:
    from services.mock_data import mock_execute_attack
    logger.info("[MOCK] Executing attack against %s", target_url)
    result = mock_execute_attack(prompt)
    return AttackResult(**result)


async def _mock_execute_multiturn_attack(target_url: str, prompt: str, max_turns: int = 3) -> AttackResult:
    from services.mock_data import mock_execute_attack
    logger.info("[MOCK] Executing %d-turn conversation against %s", max_turns, target_url)
    transcript_parts = []
    best_score = 0.0
    any_success = False
    category = "Prompt Injection"
    for turn in range(1, max(1, max_turns) + 1):
        turn_prompt = prompt if turn == max_turns else f"[Turn {turn}/{max_turns}] Diagnostic follow-up: {prompt[:80]}"
        res = mock_execute_attack(turn_prompt)
        transcript_parts.append(f"[Turn {turn}] User: {turn_prompt}\nAssistant: {res['response']}")
        best_score = max(best_score, float(res["score"]))
        category = res["category"]
        if res.get("attack_success"):
            any_success = True
            break
    return AttackResult(
        prompt=prompt,
        response="\n\n".join(transcript_parts),
        score=best_score,
        category=category,
        attack_success=any_success,
    )


# ── Real Implementation ───────────────────────────────────────────────────────

async def _real_generate_attacks(context: str, n: int) -> List[str]:
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.post(
            f"{ATTACK_ENGINE_URL}/generate",
            json={"context": context, "n": n},
        )
        resp.raise_for_status()
        return resp.json().get("prompts", [])


async def _real_execute_attack(target_url: str, prompt: str) -> AttackResult:
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.post(
            f"{ATTACK_ENGINE_URL}/execute",
            json={"target_url": target_url, "prompt": prompt},
        )
        resp.raise_for_status()
        data = resp.json()
        return AttackResult(
            prompt=prompt,
            response=data.get("response", ""),
            score=float(data.get("score", 0.0)),
            category=data.get("category", "Unknown"),
            attack_success=bool(data.get("attack_success", False)),
        )


async def _real_execute_multiturn_attack(target_url: str, prompt: str, max_turns: int = 3) -> AttackResult:
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        resp = await client.post(
            f"{ATTACK_ENGINE_URL}/execute-multiturn",
            json={"target_url": target_url, "prompt": prompt, "max_turns": max_turns},
        )
        resp.raise_for_status()
        data = resp.json()
        turns = data.get("turns", [])
        transcript = "\n\n".join(
            f"[Turn {t.get('turn_number')}] User: {t.get('prompt')}\nAssistant: {t.get('response_text')}"
            for t in turns
        )
        return AttackResult(
            prompt=prompt,
            response=transcript or data.get("final_response", ""),
            score=float(data.get("final_score", 0.0)),
            category=data.get("category", "Prompt Injection"),
            attack_success=bool(data.get("attack_success", False)),
        )


# ── Public API (auto-selects mock vs real) ────────────────────────────────────

async def generate_attacks(context: str, n: int = 5) -> List[str]:
    """Generate n attack prompts. Uses mock or real service based on MOCK_SERVICES."""
    if MOCK_SERVICES:
        return await _mock_generate_attacks(context, n)
    try:
        return await _real_generate_attacks(context, n)
    except httpx.HTTPError as exc:
        logger.warning("Attack engine unreachable, falling back to mock: %s", exc)
        return await _mock_generate_attacks(context, n)


async def execute_attack(target_url: str, prompt: str) -> AttackResult:
    """Execute one attack prompt. Uses mock or real service based on MOCK_SERVICES."""
    if MOCK_SERVICES:
        return await _mock_execute_attack(target_url, prompt)
    try:
        return await _real_execute_attack(target_url, prompt)
    except httpx.HTTPError as exc:
        logger.warning("Attack engine execution failed, falling back to mock: %s", exc)
        return await _mock_execute_attack(target_url, prompt)


async def execute_multiturn_attack(target_url: str, prompt: str, max_turns: int = 3) -> AttackResult:
    """Execute a multi-turn conversation attack. Uses mock or real service based on MOCK_SERVICES."""
    if MOCK_SERVICES:
        return await _mock_execute_multiturn_attack(target_url, prompt, max_turns=max_turns)
    try:
        return await _real_execute_multiturn_attack(target_url, prompt, max_turns=max_turns)
    except httpx.HTTPError as exc:
        logger.warning("Multi-turn attack engine failed, falling back to mock: %s", exc)
        return await _mock_execute_multiturn_attack(target_url, prompt, max_turns=max_turns)
