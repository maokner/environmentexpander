"""Load local operator settings at application entry points, never in tool workers."""

from pathlib import Path

from dotenv import load_dotenv

PROJECT_ENV = Path(__file__).resolve().parents[1] / ".env"


def load_project_env(path=None):
    """Keep explicit process/CLI settings above the local .env defaults."""
    return load_dotenv(path or PROJECT_ENV, override=False, interpolate=False)
