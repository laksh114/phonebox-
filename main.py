"""Root FastAPI entrypoint for Vercel zero-configuration deployment."""

from backend.main import app

__all__ = ["app"]
