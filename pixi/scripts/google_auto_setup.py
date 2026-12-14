"""Entry point for PIXI Google auto-setup."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from google_setup.orchestrator import main

if __name__ == "__main__":
    raise SystemExit(main())
