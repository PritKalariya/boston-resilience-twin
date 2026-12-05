"""The Vertex AI generateContent call, against a fake session: what is sent, and how each answer is read."""

import pytest
import requests
from conftest import PROJECT, with_settings
from google.auth.exceptions import RefreshError

from agents.gemini import Gemini, GeminiError, endpoint, parse


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self.payload = payload
        self.text = text

    def json(self):
        if self.payload is None:
            raise ValueError("not JSON")
        return self.payload


class FakeSession:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def reply(text="Advisory forecast.", reason="STOP", **extra):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": reason}],
            "usageMetadata": {"promptTokenCount": 812, "candidatesTokenCount": 140, "thoughtsTokenCount": 95,
                              "totalTokenCount": 1047, "trafficType": "ON_DEMAND"}, **extra}


@pytest.mark.parametrize("location,url", [
    ("global", "https://aiplatform.googleapis.com/v1/projects/p/locations/global/publishers/google/models/m:generateContent"),
    ("us", "https://aiplatform.us.rep.googleapis.com/v1/projects/p/locations/us/publishers/google/models/m:generateContent"),
    ("us-east1", "https://us-east1-aiplatform.googleapis.com/v1/projects/p/locations/us-east1/publishers/google/models/m:generateContent"),
])
def test_the_endpoint_follows_the_location(location, url):
    assert endpoint("p", location, "m") == url


def test_generate_sends_the_prompt_and_the_settings_and_no_sampling(settings):
    session = FakeSession(FakeResponse(payload=reply("The brief.")))
    answer = Gemini(session, settings).generate("the rules", "the facts")
    assert answer.text == "The brief."
    assert answer.usage == {"promptTokenCount": 812, "candidatesTokenCount": 140, "thoughtsTokenCount": 95,
                            "totalTokenCount": 1047}
    call = session.calls[0]
    assert call["url"] == (f"https://aiplatform.googleapis.com/v1/projects/{PROJECT}/locations/global/publishers/"
                           "google/models/gemini-3.8-flash:generateContent")
    assert call["timeout"] == settings.gemini_timeout_seconds
    assert call["json"] == {
        "systemInstruction": {"parts": [{"text": "the rules"}]},
        "contents": [{"role": "user", "parts": [{"text": "the facts"}]}],
        "generationConfig": {"maxOutputTokens": 4096, "thinkingConfig": {"thinkingLevel": "LOW"}}}
    # gemini-3.8-flash ignores sampling parameters and refuses penalties: none is sent.
    assert not {"temperature", "topP", "topK", "presencePenalty", "frequencyPenalty"} & set(call["json"]["generationConfig"])


def test_the_thinking_level_and_token_limit_are_settings(settings):
    session = FakeSession(FakeResponse(payload=reply()))
    Gemini(session, with_settings(settings, gemini_thinking_level="MEDIUM", gemini_max_output_tokens=900)).generate("s", "p")
    assert session.calls[0]["json"]["generationConfig"] == {"maxOutputTokens": 900,
                                                           "thinkingConfig": {"thinkingLevel": "MEDIUM"}}


def test_parse_joins_the_text_parts_and_skips_thoughts():
    payload = reply()
    payload["candidates"][0]["content"]["parts"] = [{"text": "thinking", "thought": True}, {"text": "One. "},
                                                    {"text": "Two."}, "not a part"]
    assert parse(payload).text == "One. Two."


@pytest.mark.parametrize("payload,message,retryable", [
    ({"promptFeedback": {"blockReason": "SAFETY"}}, r"no text \(SAFETY\)", False),
    ({}, r"no text \(no candidate\)", False),
    (reply(reason="SAFETY"), "stopped with SAFETY", False),
    (reply(reason="MAX_TOKENS"), "stopped with MAX_TOKENS", True),
    (reply(text="   "), "has no text", True),
])
def test_a_reply_without_a_usable_text(payload, message, retryable):
    with pytest.raises(GeminiError, match=message) as caught:
        parse(payload)
    assert caught.value.retryable is retryable


@pytest.mark.parametrize("answer,message,retryable", [
    (FakeResponse(408, {"error": {"message": "Request timeout"}}), "answered 408: Request timeout", True),
    (FakeResponse(429, {"error": {"message": "Resource exhausted"}}), "answered 429: Resource exhausted", True),
    (FakeResponse(503, None, "Service\n  unavailable"), "answered 503: Service unavailable", True),
    (FakeResponse(403, {"error": {"message": "Permission 'aiplatform.endpoints.predict' denied"}}),
     "answered 403: Permission 'aiplatform.endpoints.predict' denied", False),
    (FakeResponse(400, {"error": "not an object"}, "bad"), "answered 400: bad", False),
    (requests.ConnectionError("reset"), "failed: ConnectionError", True),
    (RefreshError("metadata server"), "failed: RefreshError", True),
    (FakeResponse(200, None), "not JSON", True),
    (FakeResponse(200, ["a", "list"]), "not a JSON object", True),
])
def test_a_failed_call(settings, answer, message, retryable):
    with pytest.raises(GeminiError, match=message) as caught:
        Gemini(FakeSession(answer), settings).generate("s", "p")
    assert caught.value.retryable is retryable
