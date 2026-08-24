"""Smart auto-routing: pick the best free model from the prompt intent.

This is a heuristic classifier. It never calls the network. When the client
sends model="auto", the gateway runs this to choose a concrete free model.
"""
from __future__ import annotations

import re

_CODING = [
    "code", "function", "debug", "bug", "python", "javascript", "typescript",
    "java", " c++", " c#", "sql", "script", "compile", "algorithm", "api",
    "class ", "def ", "regex", "html", "css", "react", "node", "rust",
    "bash", "shell", "terminal", "github", "program", "software", "lambda",
    "docker", "kubernetes", "flutter",
]
_REASONING = [
    "reason", "think step", "step by step", "math", "calculate", "solve",
    "prove", "logic", "why ", "deduce", "inference", "estimate",
    "probability", "analyze", "explain", "summarize",
]
_IMAGE_HINT = ["image", "picture", "photo", "describe this", "what is in", "screenshot", "diagram"]


def _extract_last_user(messages) -> tuple[str, bool]:
    text, has_image = "", False
    if isinstance(messages, list):
        for m in reversed(messages):
            if m.get("role") != "user":
                continue
            c = m.get("content")
            if isinstance(c, str):
                text = c
            elif isinstance(c, list):
                for part in c:
                    if isinstance(part, dict):
                        if part.get("type") == "text":
                            text += part.get("text", "")
                        elif part.get("type") == "image_url":
                            has_image = True
            break
    return text, has_image


def classify(messages) -> tuple[str, str]:
    """Return (category, reason)."""
    text, has_image = _extract_last_user(messages)
    if has_image:
        return "multimodal", "image/video input detected"
    t = text.lower()
    s = {"coding": 0.0, "reasoning": 0.0, "long": 0.0, "general": 1.0}
    for w in _CODING:
        if w in t:
            s["coding"] += 2.0
    for w in _REASONING:
        if w in t:
            s["reasoning"] += 1.5
    if len(text) > 4000:
        s["long"] += 3.0
    if len(text) > 12000:
        s["long"] += 3.0
    return max(s, key=s.get), ""


# Free-model choices per category. These ids are validated against the live
# free-model list at request time (see gateway router), falling back gracefully.
_CATEGORY_MODELS = {
    "coding": "z-ai/glm-5.2:free",
    "reasoning": "nvidia/nemotron-3-ultra-550b-a55b:free",
    "long": "nvidia/nemotron-3-ultra-550b-a55b:free",
    "multimodal": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "general": "z-ai/glm-5.2:free",
}


def route_model(messages, free_ids: set[str]) -> tuple[str, str]:
    category, reason = classify(messages)
    preferred = _CATEGORY_MODELS.get(category, "z-ai/glm-5.2:free")
    if preferred in free_ids:
        chosen = preferred
    else:
        # fall back to any known free model
        for cand in (
            "z-ai/glm-5.2:free", "liquid/lfm-2.5-2.6b:free",
            "nvidia/nemotron-3-ultra-550b-a55b:free", "openrouter/free",
        ):
            if cand in free_ids:
                chosen = cand
                break
        else:
            chosen = free_ids.pop() if free_ids else "openrouter/free"
    label = reason or category
    return chosen, label
