"""One brief from request to stored object: every status, the retries and the feedback, and what is written."""

import json
import re
from datetime import date, datetime, timezone

import pytest
from conftest import (BUCKET, DATA_VERSION, DAY, FORECAST, MODEL_VERSION, ROWS, ROWS_URI, SCHEMAS, FakeGemini,
                      contract_failures, monitoring_file, passing_text, with_settings)

from agents.bucket import StorageError
from agents.gemini import GeminiError
from agents.publish import Request, brief_path, for_gemini, run
from agents.schema import Schema

SCHEMA = Schema(SCHEMAS / "agent-brief.schema.json")
NOW = datetime(2026, 11, 25, 23, 41, 7, tzinfo=timezone.utc)
BRIEF = "forecasts/2026-11-26.brief.json"


class Critic:
    """A stand-in for D20's check(brief, read): reads every claim's source through read, as the critic must,
    then returns its script's next list of failures."""

    def __init__(self, *script):
        self.script = list(script) or [[]]
        self.read = []

    def __call__(self, brief, read):
        for claim in brief["claims"]:
            read(claim["source"]["file"])
            self.read.append(claim["source"]["file"])
        return self.script.pop(0)


def request(calls=3, dry_run=False, data_version=DATA_VERSION):
    return Request(DAY, data_version, MODEL_VERSION, calls, dry_run)


def publish(bucket, settings, gemini, critic, req=None, sleeps=None, schema=SCHEMA, **extra):
    return run(req or request(), bucket=bucket, gemini=gemini, critic=critic, settings=settings, schema=schema,
               now=lambda: NOW, sleep=(sleeps.append if sleeps is not None else lambda seconds: None), **extra)


def test_a_brief_that_passes_is_written_with_the_critic_result(bucket, settings):
    critic = Critic()
    outcome = publish(bucket, settings, FakeGemini(passing_text), critic)
    assert (outcome.status, outcome.model_calls, outcome.failures) == ("published", 1, [])
    assert outcome.brief_uri == f"gs://{BUCKET}/{BRIEF}" and brief_path(DAY) == BRIEF
    [(path, data, content_type, metadata)] = bucket.writes
    assert (path, content_type) == (BRIEF, "application/json")
    assert metadata == {"critic": "pass", "critic_checked_at_utc": "2026-11-25T23:41:07Z",
                        "gemini_model": "gemini-fake", "model_calls": "1", "service_revision": "local"}
    brief = json.loads(data)
    assert brief["text"] == outcome.text
    assert SCHEMA.errors(brief) == []
    assert contract_failures(brief, bucket.files) == []
    assert set(critic.read) == {f"gs://{BUCKET}/{FORECAST}", ROWS_URI}
    assert outcome.tokens == {"promptTokenCount": 900, "totalTokenCount": 1200}
    [attempt] = outcome.attempts
    assert {key: attempt[key] for key in ("call", "result", "failures", "tokens", "text")} == {
        "call": 1, "result": "passed", "failures": [], "tokens": {"promptTokenCount": 900, "totalTokenCount": 1200},
        "text": None}
    assert attempt["latency_ms"] >= 0


def test_the_metadata_names_the_service_revision(bucket, settings):
    publish(bucket, settings, FakeGemini(passing_text), Critic(), revision="brt-agent-00007-xyz")
    assert bucket.writes[0][3]["service_revision"] == "brt-agent-00007-xyz"


def test_a_brief_with_measured_health_passes_the_contract(bucket, settings):
    bucket.files["monitoring/2026-11-26.json"] = monitoring_file("2026-12-03.json")
    outcome = publish(bucket, settings, FakeGemini(passing_text), Critic())
    brief = json.loads(bucket.writes[0][1])
    assert outcome.status == "published"
    assert brief["model_health"]["recall"] == {"value": 0.7, "reason": None}
    assert SCHEMA.errors(brief) == [] and contract_failures(brief, bucket.files) == []
    assert "0.70" in brief["text"]


def test_a_rejected_text_comes_back_with_its_failures_for_a_revision(bucket, settings):
    gemini = FakeGemini(lambda prompt: passing_text(prompt) + " Written on 2026-11-25.", passing_text)
    outcome = publish(bucket, settings, gemini, Critic())
    assert (outcome.status, outcome.model_calls) == ("published", 2)
    first, second = (prompt for _, prompt in gemini.prompts)
    assert "<previous_text>" not in first and "<feedback>" not in first
    rejected = passing_text(first) + " Written on 2026-11-25."
    assert f"<previous_text>\n{rejected}\n</previous_text>\n<feedback>\n- the text writes digits itself (2026-11-25.)" in second
    assert "revise your previous text" in second
    assert [attempt["result"] for attempt in outcome.attempts] == ["checks_failed", "passed"]
    assert outcome.attempts[0]["text"] == rejected
    assert outcome.attempts[0]["failures"][0].startswith("the text writes digits itself (2026-11-25.)")


def test_a_critic_failure_reaches_gemini_with_the_key_not_the_claim_id(bucket, settings):
    gemini = FakeGemini(passing_text, passing_text)
    # c8 is Roxbury's alert count, one claim of the fact {f4} that the three neighborhoods share.
    outcome = publish(bucket, settings, gemini, Critic(["c8: wording reads as a cause"], []))
    assert (outcome.status, outcome.model_calls) == ("published", 2)
    retry = gemini.prompts[1][1]
    assert "\n- critic: {f4}: wording reads as a cause\n</feedback>" in retry and "c8" not in retry
    assert (outcome.attempts[0]["result"], outcome.attempts[0]["failures"]) == (
        "critic_failed", ["critic: c8: wording reads as a cause"])


def test_for_gemini_replaces_only_known_claim_ids():
    assert for_gemini("critic: c3 and c99 differ; abc3 stays", {"c3": "f2"}) == "critic: {f2} and c99 differ; abc3 stays"


def test_nothing_is_written_when_no_text_passes_within_the_calls(bucket, settings):
    gemini = FakeGemini(*["Advisory forecast. It is flagged because of rain."] * 3)
    outcome = publish(bucket, settings, gemini, Critic())
    assert (outcome.status, outcome.model_calls, bucket.writes) == ("rejected", 3, [])
    assert any("'because'" in failure for failure in outcome.failures)
    assert [attempt["result"] for attempt in outcome.attempts] == ["checks_failed"] * 3


@pytest.mark.parametrize("asked,allowed,made", [(1, 3, 1), (5, 3, 3), (2, 1, 1)])
def test_the_calls_are_the_smaller_of_the_request_and_the_setting(bucket, settings, asked, allowed, made):
    gemini = FakeGemini(*["no"] * made)
    outcome = publish(bucket, with_settings(settings, max_calls_per_request=allowed), gemini, Critic(), request(asked))
    assert outcome.model_calls == made and len(gemini.prompts) == made and not gemini.script


def test_without_the_critic_nothing_is_called_or_written(bucket, settings):
    outcome = publish(bucket, settings, FakeGemini(), None)
    assert (outcome.status, outcome.model_calls, bucket.writes) == ("no_critic", 0, [])
    assert outcome.failures == ["the critic (D20, agents.critic) is not installed; no brief is published without it"]


def test_a_dry_run_calls_gemini_and_checks_but_writes_nothing(bucket, settings):
    outcome = publish(bucket, settings, FakeGemini(passing_text), None, request(dry_run=True))
    assert (outcome.status, outcome.model_calls, bucket.writes, outcome.brief_uri) == ("dry_run", 1, [], None)
    assert outcome.text.startswith("Advisory forecast for tomorrow, for human review.")
    assert publish(bucket, settings, FakeGemini("no digits, no keys"), None, request(1, dry_run=True)).status == "rejected"


@pytest.mark.parametrize("change,status,failure", [
    (lambda files: files.pop("manifests/2026-11-25.json"), "missing_input", "no data manifest"),
    (lambda files: files.update({FORECAST: b"not parquet"}), "bad_input", "is not readable parquet"),
    (lambda files: files.update({ROWS: files[ROWS] + b"\0"}), "bad_input", "its manifest gives"),
])
def test_input_failures_are_statuses_and_spend_no_call(bucket, settings, change, status, failure):
    change(bucket.files)
    outcome = publish(bucket, settings, FakeGemini(), Critic())
    assert (outcome.status, outcome.model_calls, bucket.writes) == (status, 0, [])
    assert len(outcome.failures) == 1 and failure in outcome.failures[0]


def test_a_stale_request_spends_no_call(bucket, settings):
    outcome = publish(bucket, settings, FakeGemini(), Critic(), request(data_version="sha256:" + "1" * 64))
    assert (outcome.status, outcome.model_calls) == ("stale", 0)
    assert re.search("was rewritten after the request", outcome.failures[0])


def test_a_retryable_gemini_error_waits_and_tries_again(bucket, settings):
    sleeps = []
    gemini = FakeGemini(GeminiError("Vertex AI answered 429: busy", retryable=True), passing_text)
    outcome = publish(bucket, settings, gemini, Critic(), sleeps=sleeps)
    assert (outcome.status, outcome.model_calls, sleeps) == ("published", 2, [settings.gemini_retry_wait_seconds])
    # A Gemini error is not the text's fault: it is not sent back as feedback.
    assert "<feedback>" not in gemini.prompts[1][1] and "<previous_text>" not in gemini.prompts[1][1]
    assert outcome.attempts[0] == {"call": 1, "result": "gemini_error", "failures": ["Vertex AI answered 429: busy"],
                                   "tokens": {}, "latency_ms": outcome.attempts[0]["latency_ms"], "text": None}


def test_each_wait_doubles_the_one_before(bucket, settings):
    sleeps = []
    gemini = FakeGemini(GeminiError("Vertex AI answered 429: busy", retryable=True),
                        GeminiError("Vertex AI answered 408: request timeout", retryable=True), passing_text)
    outcome = publish(bucket, settings, gemini, Critic(), sleeps=sleeps)
    assert settings.gemini_retry_wait_seconds == 5
    assert (outcome.status, outcome.model_calls, sleeps) == ("published", 3, [5, 10])
    assert [attempt["result"] for attempt in outcome.attempts] == ["gemini_error", "gemini_error", "passed"]


def test_a_rejected_text_keeps_its_feedback_through_a_gemini_error(bucket, settings):
    sleeps = []
    gemini = FakeGemini(lambda prompt: passing_text(prompt) + " Written on 2026-11-25.",
                        GeminiError("Vertex AI answered 503: down", retryable=True), passing_text)
    outcome = publish(bucket, settings, gemini, Critic(), sleeps=sleeps)
    assert (outcome.status, outcome.model_calls, sleeps) == ("published", 3, [5])
    assert "- the text writes digits itself (2026-11-25.)" in gemini.prompts[2][1]


def test_no_wait_after_the_last_call(bucket, settings):
    sleeps = []
    gemini = FakeGemini(GeminiError("Vertex AI answered 503: down", retryable=True))
    outcome = publish(bucket, settings, gemini, Critic(), request(1), sleeps)
    assert (outcome.status, outcome.failures, sleeps) == ("rejected", ["Vertex AI answered 503: down"], [])


def test_a_refused_call_is_not_tried_again(bucket, settings):
    gemini = FakeGemini(GeminiError("Vertex AI answered 403: denied", retryable=False))
    outcome = publish(bucket, settings, gemini, Critic())
    assert (outcome.status, outcome.model_calls, outcome.failures) == ("rejected", 1, ["Vertex AI answered 403: denied"])


class BrokenSchema:
    def errors(self, document):
        return ["flagged/0/unit: 'Atlantis' is not one of the units"]


def test_a_draft_that_breaks_the_schema_is_bad_input_and_spends_no_call(bucket, settings):
    # FakeGemini() has no script: a call would fail the test.
    outcome = publish(bucket, settings, FakeGemini(), Critic(), schema=BrokenSchema())
    assert (outcome.status, outcome.model_calls, bucket.writes, outcome.attempts) == ("bad_input", 0, [], [])
    assert outcome.failures == ["schema: flagged/0/unit: 'Atlantis' is not one of the units"]


class TextSchema:
    """The contract's schema plus a rule on the text alone, so only what Gemini writes can break it."""

    def errors(self, document):
        return SCHEMA.errors(document) + (["text: 'Written' is not allowed"] if "Written" in document["text"] else [])


def test_a_text_that_breaks_the_schema_goes_back_as_feedback(bucket, settings):
    gemini = FakeGemini(lambda prompt: passing_text(prompt) + " Written today.", passing_text)
    outcome = publish(bucket, settings, gemini, Critic(), schema=TextSchema())
    assert (outcome.status, outcome.model_calls) == ("published", 2)
    assert outcome.attempts[0]["result"] == "schema_failed"
    assert "\n- schema: text: 'Written' is not allowed\n</feedback>" in gemini.prompts[1][1]


def test_a_critic_that_crashes_or_answers_wrong_stops_at_once(bucket, settings):
    def crashing(brief, read):
        raise ValueError("unexpected claim")

    outcome = publish(bucket, settings, FakeGemini(passing_text), crashing)
    assert (outcome.status, outcome.model_calls) == ("rejected", 1)
    assert outcome.failures == ["the critic failed: ValueError: unexpected claim"]
    assert outcome.attempts[0]["result"] == "critic_crashed" and outcome.attempts[0]["text"]
    outcome = publish(bucket, settings, FakeGemini(passing_text), lambda brief, read: "pass")
    assert outcome.failures == ["the critic returned str, not a list of failures"]


def test_a_storage_failure_in_the_critic_passes_up(bucket, settings):
    def reading(brief, read):
        bucket.broken.add(FORECAST)
        read(f"gs://{BUCKET}/{FORECAST}")
        return []

    with pytest.raises(StorageError):
        publish(bucket, settings, FakeGemini(passing_text), reading)


def test_the_body_the_evening_run_reads(bucket, settings):
    outcome = publish(bucket, settings, FakeGemini(passing_text), Critic())
    assert outcome.body() == {"status": "published", "forecast_date": "2026-11-26", "brief_uri": outcome.brief_uri,
                              "text": outcome.text, "failures": [], "model_calls": 1}
    assert date.fromisoformat(outcome.body()["forecast_date"]) == DAY
