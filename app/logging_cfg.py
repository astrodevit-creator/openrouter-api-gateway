"""Structured logging with secret redaction.

All logs go through this module so that any value that looks like an API key
or token is redacted before it reaches the console/file. This prevents the
OpenRouter admin key or gateway keys from leaking into logs.
"""
from __future__ import annotations

import logging
import re

# Patterns that look like secrets: sk-..., sk-or-..., Bearer ..., long hex, etc.
_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{8,})"
    r"|(sk-or-v1-[A-Za-z0-9]+)"
    r"|(Bearer\s+[A-Za-z0-9_\-\.]+)"
    r"|(Authorization[\"']?\s*:\s*[\"']?Bearer[^\s\"',}]+)"
    r"|(password[\"']?\s*:\s*[\"']?[^,\"'\s}]{4,})",
    re.IGNORECASE,
)


def redact(value: str) -> str:
    if not isinstance(value, str):
        value = str(value)

    def _mask(m: re.Match) -> str:
        token = m.group(0)
        # keep a short prefix, mask the rest
        if len(token) <= 6:
            return "***"
        return token[:6] + "***"

    return _SECRET_RE.sub(_mask, value)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Redact the message
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        # Redact any %-formatted args that are strings
        if isinstance(record.args, tuple):
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: (redact(v) if isinstance(v, str) else v) for k, v in record.args.items()}
        return True


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.addFilter(RedactingFilter())
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"
    )
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # Quiet noisy libs
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
