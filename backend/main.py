"""Compatibility shim — primary FastAPI app lives in root main.py."""

from main import app as _app  # noqa: F401  (avoid 'app' name in module scope)
from main import config_store  # noqa: F401

__all__ = ["_app", "config_store"]

if __name__ == "__main__":
    import uvicorn
    from backend.config import HOST, PORT

    uvicorn.run("main:app", host=HOST, port=PORT, log_level="info")

