"""Integrated object intelligence for PIXI live vision (see detector.py)."""
from .db import db
from .detector import LiveObjectDetector, get_object_detector

__all__ = ["LiveObjectDetector", "get_object_detector", "db"]
