"""Shared camera registry and authoritative recording state machine.

All PIXI environments (New Mode, Character Workspace Mode and AR Mode) share
one camera selection and one recording state.  The browser owns the physical
``MediaStream``/``MediaRecorder``; this backend module stores the shared
selection, presence and state transitions so every view, the LLM context and
the HTTP API agree on what is happening.

States: IDLE -> INITIALIZING -> RECORDING -> STOPPING -> PROCESSING ->
COMPLETED/FAILED -> IDLE (see ``types.RecordingState``).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from .. import db
from .types import CameraStatus, RecordingState

log = logging.getLogger("pixi.vision.camera")

_SETTING_DEVICE = "camera_device_id"
_SETTING_LABEL = "camera_device_label"

# state -> states it may move to
_TRANSITIONS: dict[str, set[str]] = {
    RecordingState.IDLE.value: {
        RecordingState.INITIALIZING.value, RecordingState.RECORDING.value,
        RecordingState.FAILED.value,
    },
    RecordingState.INITIALIZING.value: {
        RecordingState.RECORDING.value, RecordingState.IDLE.value,
        RecordingState.FAILED.value,
    },
    RecordingState.RECORDING.value: {
        RecordingState.STOPPING.value, RecordingState.FAILED.value,
    },
    RecordingState.STOPPING.value: {
        RecordingState.PROCESSING.value, RecordingState.FAILED.value,
        RecordingState.IDLE.value,
    },
    RecordingState.PROCESSING.value: {
        RecordingState.COMPLETED.value, RecordingState.FAILED.value,
        RecordingState.IDLE.value,
    },
    RecordingState.COMPLETED.value: {
        RecordingState.IDLE.value, RecordingState.INITIALIZING.value,
        RecordingState.RECORDING.value,
    },
    RecordingState.FAILED.value: {
        RecordingState.IDLE.value, RecordingState.INITIALIZING.value,
        RecordingState.RECORDING.value,
    },
}


class CameraManager:
    """Thread-safe camera/recording shared state persisted in settings."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._device_id = ""
        self._device_label = ""
        self._loaded = False
        self._status = CameraStatus.IDLE.value
        self._error = ""
        self._active_views: dict[str, float] = {}
        self._last_frame_at = 0.0
        self._last_heartbeat_at = 0.0
        self._frame_seq = 0
        # recording state
        self._rec_state = RecordingState.IDLE.value
        self._rec_started_at = 0.0
        self._rec_source = ""
        self._rec_error = ""
        self._rec_media_id = ""
        self._rec_updates_at = 0.0
        self._rec_transitions: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ #
    # persistence
    # ------------------------------------------------------------------ #
    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            self._device_id = str(db.get_setting(_SETTING_DEVICE, "") or "")
            self._device_label = str(db.get_setting(_SETTING_LABEL, "") or "")
        except Exception:
            log.debug("camera settings load failed", exc_info=True)

    def select_device(self, device_id: str, label: str = "") -> dict[str, Any]:
        with self._lock:
            self._load()
            self._device_id = str(device_id or "").strip()[:256]
            self._device_label = str(label or "").strip()[:160]
            try:
                with db.connect() as conn:
                    db.set_setting(conn, _SETTING_DEVICE, self._device_id)
                    db.set_setting(conn, _SETTING_LABEL, self._device_label)
                    conn.commit()
            except Exception:
                log.warning("camera selection could not be persisted", exc_info=True)
            return self.snapshot()

    # ------------------------------------------------------------------ #
    # camera presence / heartbeat
    # ------------------------------------------------------------------ #
    def set_status(self, status: str, *, error: str = "", source: str = "") -> dict[str, Any]:
        clean = str(status or "").strip().lower()
        if clean not in {s.value for s in CameraStatus}:
            clean = CameraStatus.IDLE.value
        with self._lock:
            self._status = clean
            self._error = str(error or "")[:300]
            self._last_heartbeat_at = time.time()
            if source and clean == CameraStatus.ACTIVE.value:
                self._active_views[source] = self._last_heartbeat_at
            return self._camera_snapshot_locked()

    def touch(self, source: str = "", frame: bool = False) -> None:
        now = time.time()
        with self._lock:
            self._last_heartbeat_at = now
            if source:
                self._active_views[source] = now
            if frame:
                self._last_frame_at = now
                self._frame_seq += 1
                if self._status != CameraStatus.ACTIVE.value:
                    self._status = CameraStatus.ACTIVE.value
                    self._error = ""

    def attach_source(self, source: str) -> dict[str, Any]:
        with self._lock:
            self._active_views[str(source or "main")] = time.time()
            self._last_heartbeat_at = time.time()
            return self._camera_snapshot_locked()

    def detach_source(self, source: str) -> dict[str, Any]:
        with self._lock:
            self._active_views.pop(str(source or ""), None)
            if not self._active_views and self._status == CameraStatus.ACTIVE.value:
                self._status = CameraStatus.IDLE.value
            return self._camera_snapshot_locked()

    # ------------------------------------------------------------------ #
    # recording state machine
    # ------------------------------------------------------------------ #
    def can_transition(self, state: str) -> bool:
        with self._lock:
            return self._can_locked(str(state or "").strip().upper())

    def _can_locked(self, target: str) -> bool:
        target = target.upper()
        if target not in _TRANSITIONS:
            return False
        return target in _TRANSITIONS.get(self._rec_state, set()) or target == self._rec_state

    def transition(
        self,
        target: str,
        *,
        source: str = "",
        duration: float = 0.0,
        media_id: str = "",
        error: str = "",
        allow_force: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Move the shared recording state machine and return the snapshot.

        ``force``/``allow_force`` are only used for local recovery/reset operations.
        """
        allow_force = bool(allow_force or force)
        tgt = str(target or "").strip().upper()
        if tgt not in _TRANSITIONS:
            return {"ok": False, "error": f"Unknown recording state: {target}",
                    "recording": self.recording_snapshot()}
        with self._lock:
            if tgt != self._rec_state and not self._can_locked(tgt):
                if not allow_force:
                    return {
                        "ok": False,
                        "error": f"Invalid recording transition {self._rec_state} -> {tgt}.",
                        "recording": self._recording_snapshot_locked(),
                    }
                log.warning("forced recording transition %s -> %s", self._rec_state, tgt)
            prev = self._rec_state
            now = time.time()
            self._rec_state = tgt
            self._rec_updates_at = now
            if tgt in (RecordingState.INITIALIZING.value, RecordingState.RECORDING.value):
                if prev not in (RecordingState.RECORDING.value,):
                    self._rec_started_at = now
                self._rec_source = str(source or self._rec_source or "")[:40]
                self._rec_error = ""
                self._rec_media_id = ""
            elif tgt in (RecordingState.COMPLETED.value, RecordingState.FAILED.value):
                self._rec_error = str(error or "")[:400]
                if media_id:
                    self._rec_media_id = str(media_id)
            elif tgt == RecordingState.IDLE.value:
                self._rec_started_at = 0.0
                self._rec_error = ""
                self._rec_source = ""
                self._rec_media_id = ""
            elif tgt in (RecordingState.STOPPING.value, RecordingState.PROCESSING.value):
                if media_id:
                    self._rec_media_id = str(media_id)
            self._rec_duration_hint = float(duration or 0.0)
            self._rec_transitions.append({
                "from": prev, "to": tgt, "at": now, "source": self._rec_source,
                "duration": float(duration or 0.0), "media_id": self._rec_media_id,
                "error": self._rec_error,
            })
            self._rec_transitions = self._rec_transitions[-24:]
            if tgt == RecordingState.FAILED.value:
                self._status = CameraStatus.ERROR.value if self._status == CameraStatus.ACTIVE.value else self._status
            return {"ok": True, "recording": self._recording_snapshot_locked(now)}

    # ------------------------------------------------------------------ #
    # snapshots
    # ------------------------------------------------------------------ #
    def _camera_snapshot_locked(self) -> dict[str, Any]:
        self._load()
        now = time.time()
        self._active_views = {
            k: v for k, v in self._active_views.items() if now - float(v) <= 30.0
        }
        return {
            "device_id": self._device_id,
            "device_label": self._device_label,
            "status": self._status,
            "error": self._error,
            "active_views": sorted(self._active_views.keys()),
            "last_frame_at": self._last_frame_at,
            "last_heartbeat_at": self._last_heartbeat_at,
            "frames_received": self._frame_seq,
        }

    def _recording_snapshot_locked(self, now: float | None = None) -> dict[str, Any]:
        now = now if now is not None else time.time()
        elapsed = 0.0
        if self._rec_started_at and self._rec_state in (
            RecordingState.INITIALIZING.value, RecordingState.RECORDING.value,
            RecordingState.STOPPING.value, RecordingState.PROCESSING.value,
        ):
            elapsed = max(0.0, now - self._rec_started_at)
        return {
            "state": self._rec_state,
            "started_at": self._rec_started_at,
            "elapsed": round(elapsed, 2),
            "duration_hint": round(float(getattr(self, "_rec_duration_hint", 0.0) or 0.0), 2),
            "source": self._rec_source,
            "media_id": self._rec_media_id,
            "error": self._rec_error,
            "updated_at": self._rec_updates_at,
            "transitions": list(self._rec_transitions[-8:]),
        }

    def camera_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._camera_snapshot_locked()

    def recording_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._recording_snapshot_locked()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            return {
                "camera": self._camera_snapshot_locked(),
                "recording": self._recording_snapshot_locked(now),
            }
