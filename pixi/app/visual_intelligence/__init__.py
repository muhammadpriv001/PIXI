"""Unified real-time Visual Intelligence services for PIXI.

Shared by New Mode, Character Workspace Mode and the independent AR HUD:
camera/recording state, sampled real-time vision, media library, visual
memory/teaching and consent-gated identity investigation.
"""
from .types import (
    CameraStatus,
    IdentityStatus,
    MediaType,
    RecordingState,
    VisualMemoryKind,
)
from .service import VisualIntelligenceService, get_service
from .router import router

__all__ = [
    "CameraStatus",
    "IdentityStatus",
    "MediaType",
    "RecordingState",
    "VisualMemoryKind",
    "VisualIntelligenceService",
    "get_service",
    "router",
]
