"""One brief, from request to stored object (#173): build it, ask Gemini, check, critic, write.

1. Read the inputs and build everything but the text (inputs.load, brief.build), then validate that draft
   against the contract schema with a stand-in text. A draft that breaks it is bad_input: no text can fix
   the code's own fields, so no call is spent on it.
2. Without the critic (D20, agents.critic) nothing is published: the status is no_critic and Gemini is not
   called, so no call is spent on a brief that cannot pass. A dry run skips the critic and the write.
3. Up to the request's max_model_calls, and never more than max_calls_per_request: ask Gemini for the text,
   put each number in place of its key and run the agent's checks (checks.review), validate the brief
   against the contract schema, then run the critic. A rejected text goes back to Gemini with the next call,
   with the reasons, for a revision; a critic failure that names a claim id (c3) reaches Gemini as that
   claim's key ({f3}). A Gemini error that another call can fix waits first: gemini_retry_wait_seconds, then
   twice that, and so on (Vertex AI's retry strategy). There is no jitter: one caller sends one request an
   evening.
4. On a pass, write forecasts/<D>.brief.json with the critic's result, the model, the calls and the service
   revision in the object's metadata, so the result is kept beside the brief (ADR-037). Otherwise nothing is
   written.

Outcome.attempts records each call: its number, its result (passed, gemini_error, checks_failed,
schema_failed, critic_failed or critic_crashed), the failures, the tokens, the Gemini call's time and, when
rejected, the text as Gemini wrote it. The service logs it (app.py).

Statuses: published; rejected (no text passed within the calls); stale, missing_input and bad_input (from
the inputs); no_critic; dry_run (a dry run's text passed the agent's checks and the schema).
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from agents.brief import build
from agents.bucket import Bucket, StorageError
from agents.checks import review
from agents.config import Settings
from agents.gemini import GeminiError
from agents.inputs import BadInput, MissingInput, Stale, load
from agents.prompt import SYSTEM, user_prompt
from agents.schema import Schema

Critic = Callable[[dict, Callable[[str], bytes]], list]
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# The text the draft is validated with before any call: the schema asks only that the text be a non-empty string.
DRAFT_TEXT = "(the text Gemini writes)"
CLAIM_ID = re.compile(r"\bc[0-9]+\b")


@dataclass(frozen=True)
class Request:
    forecast_date: date
    data_version: str
    model_version: str
    max_model_calls: int
    dry_run: bool = False


@dataclass
class Outcome:
    status: str
    forecast_date: str
    brief_uri: str | None = None
    text: str | None = None
    failures: list[str] = field(default_factory=list)
    model_calls: int = 0
    tokens: dict[str, int] = field(default_factory=dict)
    attempts: list[dict] = field(default_factory=list)

    def body(self) -> dict:
        return {"status": self.status, "forecast_date": self.forecast_date, "brief_uri": self.brief_uri,
                "text": self.text, "failures": self.failures, "model_calls": self.model_calls}


def brief_path(forecast_date: date) -> str:
    return f"forecasts/{forecast_date.isoformat()}.brief.json"


def _critic_failures(critic: Critic, document: dict, bucket: Bucket) -> tuple[list[str], bool]:
    """(failures, crashed). A critic that raises is a bug no other text can fix; a storage failure passes up."""
    try:
        found = critic(document, bucket.read_uri)
    except StorageError:
        raise
    except Exception as exc:
        return [f"the critic failed: {type(exc).__name__}: {exc}"], True
    if not isinstance(found, list):
        return [f"the critic returned {type(found).__name__}, not a list of failures"], True
    return [f"critic: {failure}" for failure in found], False


def for_gemini(failure: str, key_of: dict[str, str]) -> str:
    """A failure as Gemini is told it: each claim id it names becomes that claim's key."""
    return CLAIM_ID.sub(lambda match: "{" + key_of[match.group(0)] + "}" if match.group(0) in key_of
                        else match.group(0), failure)


def run(request: Request, *, bucket: Bucket, gemini, critic: Critic | None, settings: Settings, schema: Schema,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        sleep: Callable[[float], None] = time.sleep, revision: str = "local") -> Outcome:
    outcome = Outcome("rejected", request.forecast_date.isoformat())
    try:
        draft = build(load(bucket, request.forecast_date, request.data_version, request.model_version), settings)
    except (Stale, MissingInput, BadInput) as exc:
        status = {Stale: "stale", MissingInput: "missing_input", BadInput: "bad_input"}[type(exc)]
        return Outcome(status, outcome.forecast_date, failures=[str(exc)])
    invalid = schema.errors(draft.document(DRAFT_TEXT))
    if invalid:
        return Outcome("bad_input", outcome.forecast_date, failures=[f"schema: {problem}" for problem in invalid])
    if critic is None and not request.dry_run:
        return Outcome("no_critic", outcome.forecast_date,
                       failures=["the critic (D20, agents.critic) is not installed; no brief is published without it"])

    allowed = min(request.max_model_calls, settings.max_calls_per_request)
    feedback: list[str] = []
    previous: str | None = None
    waits = 0
    while outcome.model_calls < allowed:
        outcome.model_calls += 1
        attempt = {"call": outcome.model_calls, "result": "gemini_error", "failures": [], "tokens": {},
                   "latency_ms": 0.0, "text": None}
        outcome.attempts.append(attempt)
        started = time.perf_counter()
        try:
            reply = gemini.generate(SYSTEM, user_prompt(draft, feedback, previous))
        except GeminiError as exc:
            attempt.update(failures=[str(exc)], latency_ms=round((time.perf_counter() - started) * 1000, 2))
            outcome.failures = [str(exc)]
            if not exc.retryable:
                break
            if outcome.model_calls < allowed:
                sleep(settings.gemini_retry_wait_seconds * 2 ** waits)
                waits += 1
            continue
        attempt.update(tokens=dict(reply.usage), latency_ms=round((time.perf_counter() - started) * 1000, 2))
        for key, count in reply.usage.items():
            outcome.tokens[key] = outcome.tokens.get(key, 0) + count
        text, problems = review(reply.text, draft, settings)
        result = "checks_failed"
        if not problems:
            document = draft.document(text)
            problems, result = [f"schema: {problem}" for problem in schema.errors(document)], "schema_failed"
        if not problems:
            if request.dry_run:
                attempt["result"] = "passed"
                outcome.status, outcome.text, outcome.failures = "dry_run", text, []
                return outcome
            problems, crashed = _critic_failures(critic, document, bucket)
            result = "critic_crashed" if crashed else "critic_failed"
            if crashed:  # a bug in the critic, which no other text can fix
                attempt.update(result=result, failures=problems, text=reply.text)
                outcome.failures = problems
                break
        if not problems:
            path = brief_path(request.forecast_date)
            data = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            bucket.write(path, data, "application/json", {
                "critic": "pass",
                "critic_checked_at_utc": now().astimezone(timezone.utc).strftime(TIMESTAMP_FORMAT),
                "gemini_model": gemini.model,
                "model_calls": str(outcome.model_calls),
                "service_revision": revision,
            })
            attempt["result"] = "passed"
            outcome.status, outcome.brief_uri, outcome.text, outcome.failures = (
                "published", bucket.uri(path), text, [])
            return outcome
        attempt.update(result=result, failures=problems, text=reply.text)
        outcome.failures = problems
        feedback, previous = [for_gemini(problem, draft.key_of) for problem in problems], reply.text
    return outcome
