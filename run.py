#!/usr/bin/env python3
"""Entrypoint: initialize the database and start the gateway server."""
import argparse
import sys

from app.database import init_db
from app.logging_cfg import configure_logging
from app.config import get_settings

settings = get_settings()
configure_logging(settings.log_level)


def main():
    parser = argparse.ArgumentParser(description="OpenRouter Free Gateway")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    args = parser.parse_args()

    print(f"OpenRouter Free Gateway v1.0.0")
    print(f"  DB: {settings.database_url}")
    init_db()
    print("  Database initialized.")

    import uvicorn

    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level=settings.log_level.lower())


if __name__ == "__main__":
    main()
