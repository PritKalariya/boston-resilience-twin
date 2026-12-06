"""The service: /health, POST /brief's statuses and refusals, its log lines, the critic's discovery, startup."""

import json
import logging
import sys

import pytest
from conftest import CONFIG, DATA_VERSION, MODEL_VERSION, SCHEMAS, FakeBucket, FakeGemini, fixture_files, passing_text
from fastapi.testclient import TestClient

import agents
from agents import __main__ as entry
from agents import app as service
from agents.app import create_app, load_critic

BODY = {"forecast_date": "2026-11-26", "data_version": DATA_VERSION, "model_version": MODEL_VERSION,
        "max_model_calls": 3}


@pytest.fixture
def world(monkeypatch):
    """The bucket and Gemini the app makes, replaced by fakes; sessions counts the sessions it makes."""
    state = {"bucket": FakeBucket(fixture_files()), "gemini": FakeGemini(passing_text), "sessions": 0}
    monkeypatch.setattr(service.storage, "Bucket", lambda name, session: state["bucket"])
    monkeypatch.setattr(service, "Gemini", lambda session, settings: state["gemini"])
    return state


def client_for(settings, world, critic=lambda brief, read: [], session_factory=None):
    def make_session():
        world["sessions"] += 1
        return object()

    app = create_app(settings, session_factory=session_factory or make_session, critic_loader=lambda: critic,
                     sleep=lambda seconds: None)
    return TestClient(app)


def log_lines(caplog):
    return [json.loads(record.getMessage()) for record in caplog.records if record.name == "agents"]


@pytest.fixture
def caplog_agents(caplog):
    logger = logging.getLogger("agents")
    logger.addHandler(caplog.handler)
    yield caplog
    logger.removeHandler(caplog.handler)


def test_health_names_the_model_and_whether_the_critic_is_there(settings, world):
    assert client_for(settings, world).get("/health").json() == {"status": "ok", "gemini_model": "gemini-3.8-flash",
                                                                 "critic": True}
    assert client_for(settings, world, critic=None).get("/health").json()["critic"] is False


def test_a_brief_is_published_and_logged(settings, world, caplog_agents, monkeypatch):
    monkeypatch.delenv("K_REVISION", raising=False)
    response = client_for(settings, world).post("/brief", json=BODY)
    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["model_calls"], body["failures"]) == ("published", 1, [])
    assert body["brief_uri"] == "gs://boston-resilience-twin-data/forecasts/2026-11-26.brief.json"
    [line] = log_lines(caplog_agents)
    assert (line["severity"], line["message"]) == ("INFO", "brief 2026-11-26: published after 1 Gemini call")
    assert line["event"] == "brief" and line["status"] == "published" and line["dry_run"] is False
    assert line["tokens"] == {"promptTokenCount": 900, "totalTokenCount": 1200}
    assert line["gemini_model"] == "gemini-3.8-flash" and line["latency_ms"] >= 0
    assert line["service_revision"] == "local"
    assert [(attempt["call"], attempt["result"]) for attempt in line["attempts"]] == [(1, "passed")]


def test_the_revision_is_cloud_runs(settings, world, caplog_agents, monkeypatch):
    monkeypatch.setenv("K_REVISION", "brt-agent-00003-kez")
    client_for(settings, world).post("/brief", json=BODY)
    assert log_lines(caplog_agents)[0]["service_revision"] == "brt-agent-00003-kez"
    assert world["bucket"].writes[0][3]["service_revision"] == "brt-agent-00003-kez"


def test_a_brief_that_is_not_published_is_a_warning(settings, world, caplog_agents):
    world["gemini"] = FakeGemini("Forecast with 2 digits.", "Forecast with 2 digits.")
    client_for(settings, world).post("/brief", json={**BODY, "max_model_calls": 2})
    [line] = log_lines(caplog_agents)
    assert line["severity"] == "WARNING"
    assert line["message"].startswith("brief 2026-11-26: rejected after 2 Gemini calls: the text leaves out {f1}")
    assert [attempt["result"] for attempt in line["attempts"]] == ["checks_failed", "checks_failed"]
    assert line["attempts"][0]["text"] == "Forecast with 2 digits."


def test_without_the_critic_the_status_says_so(settings, world, caplog_agents):
    body = client_for(settings, world, critic=None).post("/brief", json=BODY).json()
    assert (body["status"], body["model_calls"]) == ("no_critic", 0)
    [line] = log_lines(caplog_agents)
    assert line["severity"] == "WARNING" and line["attempts"] == []
    assert line["message"] == ("brief 2026-11-26: no_critic with no Gemini call: the critic (D20, agents.critic) "
                               "is not installed; no brief is published without it")


def test_a_dry_run(settings, world):
    body = client_for(settings, world, critic=None).post("/brief", json={**BODY, "dry_run": True}).json()
    assert (body["status"], body["brief_uri"]) == ("dry_run", None)
    assert world["bucket"].writes == []


@pytest.mark.parametrize("change", [
    {"forecast_date": "2026-11-26T00:00"}, {"forecast_date": "2026-02-30"}, {"data_version": "sha256:abc"},
    {"model_version": "v1"}, {"max_model_calls": 0}, {"max_model_calls": "3"}, {"max_model_calls": True},
    {"max_model_calls": 2.0}, {"dry_run": "yes"}, {"extra": 1},
])
def test_a_body_that_is_not_a_request_is_a_422(settings, world, change):
    assert client_for(settings, world).post("/brief", json={**BODY, **change}).status_code == 422
    assert world["gemini"].prompts == []


def test_a_missing_field_is_a_422(settings, world):
    body = dict(BODY)
    del body["model_version"]
    assert client_for(settings, world).post("/brief", json=body).status_code == 422


def test_the_session_is_made_once(settings, world):
    world["gemini"] = FakeGemini(passing_text, passing_text)
    client = client_for(settings, world)
    assert [client.post("/brief", json=BODY).status_code for _ in range(2)] == [200, 200]
    assert world["sessions"] == 1


def test_no_credentials_is_a_502(settings, world, caplog_agents):
    def broken():
        raise RuntimeError("no metadata server")

    response = client_for(settings, world, session_factory=broken).post("/brief", json=BODY)
    assert (response.status_code, response.json()) == (502, {"detail": "no credentials: RuntimeError"})
    [line] = log_lines(caplog_agents)
    assert (line["severity"], line["event"], line["error"]) == ("ERROR", "brief_error", "no credentials: RuntimeError")
    assert line["message"] == "brief 2026-11-26 failed: no credentials: RuntimeError"


def test_a_bucket_that_fails_is_a_502(settings, world, caplog_agents):
    world["bucket"].broken.add("forecasts/2026-11-26.parquet")
    response = client_for(settings, world).post("/brief", json=BODY)
    assert response.status_code == 502
    assert "failed with status 503" in response.json()["detail"]
    assert log_lines(caplog_agents)[0]["event"] == "brief_error"


def test_the_critic_is_found_only_when_its_module_exists(tmp_path, monkeypatch):
    # The package path is pointed at test folders, so this holds before and after D20 adds agents/critic.py.
    monkeypatch.delitem(sys.modules, "agents.critic", raising=False)
    if hasattr(agents, "critic"):
        monkeypatch.delattr(agents, "critic")
    empty, present = tmp_path / "empty", tmp_path / "present"
    empty.mkdir()
    present.mkdir()
    (present / "critic.py").write_text("def check(brief, read):\n    return ['found']\n", encoding="utf-8")
    monkeypatch.setattr(agents, "__path__", [str(empty)])
    assert load_critic() is None
    monkeypatch.setattr(agents, "__path__", [str(present)])
    try:
        assert load_critic()({}, None) == ["found"]
    finally:
        sys.modules.pop("agents.critic", None)
        if hasattr(agents, "critic"):
            delattr(agents, "critic")


def test_main_stops_on_a_bad_setting(monkeypatch, capsys):
    monkeypatch.delenv("GEMINI_PROJECT", raising=False)
    monkeypatch.setenv("AGENT_CONFIG_DIR", str(CONFIG))
    monkeypatch.setenv("SCHEMAS_DIR", str(SCHEMAS))
    assert entry.main() == 2
    assert capsys.readouterr().err.startswith("agents: GEMINI_PROJECT is ''")


def test_main_serves_the_app_on_port(monkeypatch, settings):
    import uvicorn

    served = {}
    monkeypatch.setattr(entry, "from_env", lambda: settings)
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, access_log: served.update(host=host, port=port))
    monkeypatch.setenv("PORT", "9090")
    assert entry.main() == 0
    assert served == {"host": "0.0.0.0", "port": 9090}
