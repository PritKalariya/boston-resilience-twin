"""Gemini on Vertex AI through its REST API, generateContent, with the service's authorized session (#173).

No SDK: one call is one POST, as Model-Development/scripts/vertex_client.py calls Vertex AI. gemini-3.8-flash
takes generationConfig.thinkingConfig.thinkingLevel (LOW is the least it allows) and ignores temperature,
topP and topK, so the body sends none of them: the checks and the critic, not sampling, keep the text in line.

The host follows the location: aiplatform.googleapis.com for global, aiplatform.<us|eu>.rep.googleapis.com
for a multi-region, <region>-aiplatform.googleapis.com for a region. The runtime account needs only
aiplatform.endpoints.predict in project 2 (ADR-044, decision 10).

A failed call raises GeminiError. retryable says whether another call can help: a 408, 429, 500, 502, 503 or
504, a lost connection, a reply cut off at the token limit or one with no text can; any other status (a
refusal, 403) or a blocked prompt cannot. The statuses are the ones Vertex AI's retry strategy page names
for a retry; publish.run makes the retry and its wait.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import requests
from google.auth.exceptions import GoogleAuthError

from agents.config import Settings

RETRYABLE_STATUS = (408, 429, 500, 502, 503, 504)
USAGE_KEYS = ("promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount", "totalTokenCount")


class GeminiError(Exception):
    def __init__(self, message: str, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Reply:
    text: str
    usage: dict[str, int] = field(default_factory=dict)


def endpoint(project: str, location: str, model: str) -> str:
    if location == "global":
        host = "aiplatform.googleapis.com"
    elif location in ("us", "eu"):
        host = f"aiplatform.{location}.rep.googleapis.com"
    else:
        host = f"{location}-aiplatform.googleapis.com"
    return f"https://{host}/v1/projects/{project}/locations/{location}/publishers/google/models/{model}:generateContent"


def _message(response) -> str:
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = response.text
    return " ".join(str(message).split())[:300]


def parse(reply: dict) -> Reply:
    """The text of the first candidate. A reply with no candidate, or one that did not stop on its own, raises."""
    candidates = reply.get("candidates") or []
    if not candidates:
        blocked = (reply.get("promptFeedback") or {}).get("blockReason", "no candidate")
        raise GeminiError(f"Gemini returned no text ({blocked})", retryable=False)
    first = candidates[0]
    reason = first.get("finishReason")
    if reason != "STOP":
        raise GeminiError(f"Gemini's text stopped with {reason}", retryable=reason == "MAX_TOKENS")
    parts = (first.get("content") or {}).get("parts") or []
    text = "".join(part.get("text", "") for part in parts if isinstance(part, dict) and not part.get("thought"))
    if not text.strip():
        raise GeminiError("Gemini's reply has no text", retryable=True)
    usage = reply.get("usageMetadata") or {}
    return Reply(text=text, usage={key: usage[key] for key in USAGE_KEYS if isinstance(usage.get(key), int)})


class Gemini:
    def __init__(self, session, settings: Settings):
        self.session = session
        self.model = settings.gemini_model
        self.url = endpoint(settings.gemini_project, settings.gemini_location, settings.gemini_model)
        self.timeout = settings.gemini_timeout_seconds
        self.generation = {"maxOutputTokens": settings.gemini_max_output_tokens,
                           "thinkingConfig": {"thinkingLevel": settings.gemini_thinking_level}}

    def body(self, system: str, prompt: str) -> dict:
        return {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": self.generation}

    def generate(self, system: str, prompt: str) -> Reply:
        try:
            response = self.session.post(self.url, json=self.body(system, prompt), timeout=self.timeout)
        except (requests.RequestException, GoogleAuthError) as exc:
            raise GeminiError(f"the call to Gemini failed: {type(exc).__name__}", retryable=True) from None
        if response.status_code != 200:
            raise GeminiError(f"Vertex AI answered {response.status_code}: {_message(response)}",
                              retryable=response.status_code in RETRYABLE_STATUS)
        try:
            reply = response.json()
        except ValueError:
            raise GeminiError("Vertex AI's answer is not JSON", retryable=True) from None
        if not isinstance(reply, dict):
            raise GeminiError("Vertex AI's answer is not a JSON object", retryable=True)
        return parse(reply)
