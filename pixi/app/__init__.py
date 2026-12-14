import dotenv
import os
from pathlib import Path

# Load .env from pixi directory if present
env_path = Path(__file__).resolve().parent.parent / ".env"
if env_path.exists():
    dotenv.load_dotenv(dotenv_path=env_path, override=False)
