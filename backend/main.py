"""Compatibility re-export; the primary FastAPI app lives in root main.py for Vercel & Uvicorn."""

from main import app, config_store

__all__ = ["app", "config_store"]

if __name__ == "__main__":
    import uvicorn
    from backend.config import HOST, PORT

    uvicorn.run("main:app", host=HOST, port=PORT, log_level="info")
