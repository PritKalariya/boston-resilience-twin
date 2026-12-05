"""The FastAPI app (#173, ADR-037): GET /health and POST /brief.

POST /brief takes {"forecast_date", "data_version", "model_version", "max_model_calls"}, and "dry_run" for a
smoke test (Gemini is called and the text checked, but no critic runs and nothing is written). Every outcome
the evening run acts on is a 200 whose body names the status (publish.Outcome); a body that is not a request
is a 422; a bucket the service cannot read or write is a 502.

One JSON log line per request on stdout, which Cloud Run sends to Cloud Logging as a structured entry: its
top-level severity becomes the entry's severity (INFO for published and dry_run, WARNING for every other
status, ERROR for brief_error) and its message the line Logs Explorer shows. The line holds the status, the
calls, the tokens, the failures, each call's record (publish.Outcome.attempts) and service_revision, the
Cloud Run revision from K_REVISION ("local" elsewhere). Never a credential or the prompt.

The service is private: only airflow-vm-sa may invoke it (ADR-036), with an ID token Cloud Run checks
before a request reaches this code.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
import time
from datetime import date

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agents import bucket as storage
from agents import publish
from agents.config import Settings
from agents.gemini import Gemini
from agents.schema import Schema

log = logging.getLogger("agents")
_stdout = logging.StreamHandler(sys.stdout)
_stdout.setFormatter(logging.Formatter("%(message)s"))
INFO_STATUSES = ("published", "dry_run")


def _configure_logging() -> None:
    """One JSON object per line on stdout, which Cloud Logging keeps as the entry's jsonPayload."""
    log.setLevel(logging.INFO)
    log.propagate = False
    if _stdout not in log.handlers:
        log.addHandler(_stdout)


def load_critic():
    """D20's check(brief, read) from agents.critic, or None while it is not installed (ADR-044, decision 6)."""
    if importlib.util.find_spec("agents.critic") is None:
        return None
    from agents import critic

    return critic.check


def summary(outcome: publish.Outcome) -> str:
    """The log line's message: the date, the status, the calls and the first failure."""
    calls = outcome.model_calls
    spent = f"after {calls} Gemini call{'s' if calls != 1 else ''}" if calls else "with no Gemini call"
    line = f"brief {outcome.forecast_date}: {outcome.status} {spent}"
    return f"{line}: {outcome.failures[0]}" if outcome.failures else line


class BriefRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    forecast_date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    data_version: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    model_version: str = Field(pattern=r"^[0-9]+$")
    max_model_calls: int = Field(ge=1)
    dry_run: bool = False


def create_app(settings: Settings, session_factory=storage.default_session, critic_loader=load_critic,
               sleep=time.sleep) -> FastAPI:
    """session_factory makes the authorized session, once, on the first request."""
    _configure_logging()
    schema = Schema(settings.schema_path)
    critic = critic_loader()
    revision = os.environ.get("K_REVISION", "local")
    app = FastAPI(title="Boston Resilience Twin agent service", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.session = None

    def failed(forecast_date: str, error: str) -> JSONResponse:
        log.error(json.dumps({"severity": "ERROR", "message": f"brief {forecast_date} failed: {error}",
                              "event": "brief_error", "forecast_date": forecast_date,
                              "service_revision": revision, "error": error}))
        return JSONResponse({"detail": error}, status_code=502)

    @app.get("/health")
    def health():
        return {"status": "ok", "gemini_model": settings.gemini_model, "critic": critic is not None}

    @app.post("/brief")
    def brief(body: BriefRequest):
        started = time.perf_counter()
        try:
            day = date.fromisoformat(body.forecast_date)
        except ValueError:
            return JSONResponse({"detail": [{"loc": ["body", "forecast_date"],
                                             "msg": f"{body.forecast_date!r} is not a date"}]}, status_code=422)
        if app.state.session is None:
            try:
                app.state.session = session_factory()
            except Exception as exc:  # credentials that cannot be found, and the like
                return failed(body.forecast_date, f"no credentials: {type(exc).__name__}")
        request = publish.Request(day, body.data_version, body.model_version, body.max_model_calls, body.dry_run)
        try:
            outcome = publish.run(request, bucket=storage.Bucket(settings.data_bucket, app.state.session),
                                  gemini=Gemini(app.state.session, settings), critic=critic, settings=settings,
                                  schema=schema, sleep=sleep, revision=revision)
        except storage.StorageError as exc:
            return failed(body.forecast_date, str(exc))
        severity = "INFO" if outcome.status in INFO_STATUSES else "WARNING"
        log.log(getattr(logging, severity), json.dumps({
            "severity": severity, "message": summary(outcome), "event": "brief", "status": outcome.status,
            "forecast_date": outcome.forecast_date, "dry_run": body.dry_run, "model_calls": outcome.model_calls,
            "gemini_model": settings.gemini_model, "service_revision": revision, "tokens": outcome.tokens,
            "failures": outcome.failures, "brief_uri": outcome.brief_uri, "attempts": outcome.attempts,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2)}))
        return outcome.body()

    return app
