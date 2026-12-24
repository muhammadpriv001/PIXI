"""Typed state for PIXI's shared visual-intelligence services."""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional, TypedDict


class RecordingState(str, Enum):
    IDLE = "IDLE"
    INITIALIZING = "INITIALIZING"
    RECORDING = "RECORDING"
    STOPPING = "STOPPING"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class MediaType(str, Enum):
    IMAGE = "image"
    VIDEO = "video"


class IdentityStatus(str, Enum):
    LOCAL_KNOWN = "LOCAL_KNOWN"
    UNKNOWN = "UNKNOWN"
    INVESTIGATION_PENDING = "INVESTIGATION_PENDING"
    ONLINE_CANDIDATE = "ONLINE_CANDIDATE"
    ONLINE_CORROBORATED = "ONLINE_CORROBORATED"
    INVESTIGATION_FAILED = "INVESTIGATION_FAILED"


class CameraStatus(str, Enum):
    IDLE = "idle"
    INITIALIZING = "initializing"
    ACTIVE = "active"
    RECONNECTING = "reconnecting"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


class VisualMemoryKind(str, Enum):
    OBJECT = "object"
    PERSON = "person"


# --------------------------------------------------------------------------- #
# Structured context (illustrative typed views; dicts are JSON-serialisable)
# --------------------------------------------------------------------------- #
class BBox(TypedDict):
    x1: int
    y1: int
    x2: int
    y2: int


class VisibleObject(TypedDict, total=False):
    object_id: str
    label: str
    category: str
    confidence: float
    bbox: List[int]
    tracking_id: int
    first_seen: float
    last_seen: float
    trained_class: bool
    source: str


class VisiblePerson(TypedDict, total=False):
    face_detection_id: str
    person_tracking_id: int
    bbox: List[int]
    confidence: float
    identity_status: str
    recognized_identity: Optional[str]
    recognition_confidence: Optional[float]
    first_seen: float
    last_seen: float
    investigation: Dict[str, Any]


class MovementTrack(TypedDict, total=False):
    tracking_id: int
    bbox: List[int]
    movement_status: str
    centroid: List[float]
    velocity: List[float]
    direction: str
    trajectory: List[List[float]]
    first_seen: float
    last_seen: float


class VisualContext(TypedDict, total=False):
    timestamp: float
    frame_id: int
    camera_id: str
    camera_status: str
    source: str
    visible_objects: List[VisibleObject]
    visible_people: List[VisiblePerson]
    movement: List[MovementTrack]
    scene_changes: List[Dict[str, Any]]
    active_tasks: Dict[str, Any]
    stats: Dict[str, Any]
