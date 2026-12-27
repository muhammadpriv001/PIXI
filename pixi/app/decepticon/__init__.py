"""Decepticon integration for PIXI.

PIXI owns the face, voice and conversation; the Decepticon stack (running in
Docker) is the execution engine for authorized red-team engagements.  Maker
projects (security tooling / hardware builds) run through PIXI's existing
worker engine with internet access.

Public surface:
    store        - engagement records, scope fingerprints, approval lifecycle
    findings     - structured findings + Markdown/JSON report artifacts
    runtime      - Docker runtime manager (clone/update/rollback, compose, up/down)
    client       - thin async LangGraph HTTP client + engagement service
    engagements  - propose / approve / execute / poll / cancel
    brain        - PIXI-side conversational tool-calling layer
    proxy        - loopback OpenAI-compatible proxy auth for the stack
"""
from __future__ import annotations

ENGINE_ID = "decepticon"
PERSONA_ID = "decepticon"

from . import brain, client, engagements, findings, paths, proxy, runtime, store  # noqa: E402

__all__ = [
    "ENGINE_ID",
    "PERSONA_ID",
    "brain",
    "client",
    "engagements",
    "findings",
    "paths",
    "proxy",
    "runtime",
    "store",
]


def is_decepticon_engine(persona: dict | None) -> bool:
    """True when a persona row is bound to the Decepticon execution engine."""
    if not isinstance(persona, dict):
        return False
    return str(persona.get("agent_engine") or "").strip().lower() == ENGINE_ID
