"""Optional AI explanation layer with a deterministic, no-network fallback."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any


SYSTEM_PROMPT = """You are Balcony Buddy's evidence editor. Use only the supplied compact garden state and deterministic draft. Never invent a reading, diagnosis, plant identity, or certainty. Camera labels are probable. MQ2 is relative, not an exact concentration. Return JSON with exactly two string fields: summary and answer_to_question. Be concise, practical, and explicitly acknowledge uncertainty when inputs conflict or are missing."""


def _numeric_literals(value: Any) -> set[str]:
    encoded = json.dumps(value, sort_keys=True)
    return {match.lstrip("+") for match in re.findall(r"[-+]?\d+(?:\.\d+)?", encoded)}


def _contains_unsupported_number(text: str, allowed: set[str]) -> bool:
    for match in re.findall(r"[-+]?\d+(?:\.\d+)?", text):
        candidate = match.lstrip("+")
        if candidate not in allowed and candidate not in {"0", "1", "100"}:
            return True
    return False


class AIReasoner:
    """Calls an optional Ollama or OpenAI-compatible JSON endpoint.

    AI output may improve only the prose summary and direct answer. Actions,
    priorities, evidence, contradictions, missing inputs, and faults remain
    deterministic so a model cannot manufacture sensor evidence.
    """

    def __init__(self) -> None:
        self.url = os.getenv("BALCONY_BUDDY_AI_URL", "").strip()
        self.model = os.getenv("BALCONY_BUDDY_AI_MODEL", "").strip()
        self.api_key = os.getenv("BALCONY_BUDDY_AI_API_KEY", "").strip()
        self.last_error: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.url and self.model)

    def status(self) -> dict:
        return {
            "configured": self.configured,
            "model": self.model or None,
            "endpoint": self.url or None,
            "last_error": self.last_error,
        }

    def answer(self, question: str, state: dict, deterministic: dict) -> dict:
        if not self.configured:
            return deterministic
        try:
            content = self._request(question, state, deterministic)
            candidate = json.loads(content)
            if not isinstance(candidate, dict):
                raise ValueError("AI response was not a JSON object")
            allowed_numbers = _numeric_literals({"state": state, "draft": deterministic})
            merged = dict(deterministic)
            for field in ("summary", "answer_to_question"):
                value = candidate.get(field)
                if isinstance(value, str) and value.strip() and not _contains_unsupported_number(value, allowed_numbers):
                    merged[field] = value.strip()
            merged["engine"] = f"ai:{self.model}"
            self.last_error = None
            return merged
        except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError) as exc:
            self.last_error = str(exc)[:240]
            fallback = dict(deterministic)
            fallback["engine"] = "deterministic:fallback"
            return fallback

    def _request(self, question: str, state: dict, deterministic: dict) -> str:
        user_content = json.dumps(
            {"question": question, "garden_state": state, "deterministic_draft": deterministic},
            separators=(",", ":"),
        )
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ]
        if self.url.rstrip("/").endswith("/api/chat"):
            payload = {"model": self.model, "messages": messages, "stream": False, "format": "json"}
        else:
            payload = {"model": self.model, "messages": messages, "response_format": {"type": "json_object"}}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(
            self.url, data=json.dumps(payload).encode(), headers=headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.loads(response.read().decode())
        if self.url.rstrip("/").endswith("/api/chat"):
            return result["message"]["content"]
        return result["choices"][0]["message"]["content"]
