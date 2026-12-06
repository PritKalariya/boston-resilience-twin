from datetime import datetime, timedelta, timezone

import pytest

import evening_run
from evening_run import Settings, SettingsError, live, settings

HEADER = "setting,value,options,note\n"


def write(tmp_path, body):
    path = tmp_path / "evening_run.csv"
    path.write_text(HEADER + body)
    return path


def test_the_committed_settings():
    config = settings()
    assert config.predict_url == "https://brt-model-fd5hb7c3ia-ue.a.run.app"  # brt-model (#161, ADR-038)
    assert config.timeout_seconds == 120
    assert config.retry_waits == (30, 60, 120, 240)


def test_a_url_loses_its_trailing_slash(tmp_path):
    path = write(tmp_path, "predict_url,https://brt-model-570429679915.us-east1.run.app/,,\n"
                           "predict_timeout_seconds,60,,\npredict_retry_waits_seconds,5;10,,\n")
    assert settings(path) == Settings("https://brt-model-570429679915.us-east1.run.app", 60, (5, 10))


def test_no_waits_means_one_try(tmp_path):
    path = write(tmp_path, "predict_url,,,\npredict_timeout_seconds,60,,\npredict_retry_waits_seconds,,,\n")
    assert settings(path).retry_waits == ()


def test_a_file_saved_with_a_bom_still_reads(tmp_path):
    # A Windows editor may save the file with a byte order mark before the header.
    path = tmp_path / "evening_run.csv"
    path.write_bytes(b"\xef\xbb\xbf" + (HEADER + "predict_url,,,\npredict_timeout_seconds,60,,\n"
                                         "predict_retry_waits_seconds,5,,\n").encode("utf-8"))
    assert settings(path) == Settings("", 60, (5,))


@pytest.mark.parametrize("body, message", [
    ("predict_url,http://brt-model.run.app,,\npredict_timeout_seconds,60,,\npredict_retry_waits_seconds,5,,\n", "https://"),
    ("predict_url,,,\npredict_timeout_seconds,0,,\npredict_retry_waits_seconds,5,,\n", "1 or more"),
    ("predict_url,,,\npredict_timeout_seconds,soon,,\npredict_retry_waits_seconds,5,,\n", "whole number"),
    ("predict_url,,,\npredict_timeout_seconds,60,,\npredict_retry_waits_seconds,5;-1,,\n", "0 or more"),
    ("predict_url,,,\npredict_timeout_seconds,60,,\n", r"missing settings \['predict_retry_waits_seconds'\]"),
    ("predict_url,,,\npredict_url,,,\npredict_timeout_seconds,60,,\npredict_retry_waits_seconds,5,,\n", "repeats"),
])
def test_bad_settings_are_named(tmp_path, body, message):
    with pytest.raises(SettingsError, match=message):
        settings(write(tmp_path, body))


def test_settings_need_their_columns(tmp_path):
    path = tmp_path / "evening_run.csv"
    path.write_text("name,value\npredict_url,\n")
    with pytest.raises(SettingsError, match="needs the columns setting and value"):
        settings(path)


def test_the_committed_brief_settings():
    config = evening_run.brief_settings()
    assert config.agent_url == "https://brt-agent-fd5hb7c3ia-ue.a.run.app"  # brt-agent (#173, ADR-044)
    assert config.timeout_seconds > 300  # the service's own request timeout (agent.tf), so its answer comes first
    assert (config.calls_per_request, config.calls_per_evening) == (3, 10)  # ADR-044 decision 8


BRIEF_ROWS = ("agent_url,https://brt-agent.example.a.run.app/,,\nagent_timeout_seconds,330,,\n"
              "brief_calls_per_request,3,,\nbrief_calls_per_evening,10,,\n")


def test_the_brief_settings_sit_beside_the_scoring_ones(tmp_path):
    path = write(tmp_path, "predict_url,,,\npredict_timeout_seconds,60,,\npredict_retry_waits_seconds,5,,\n" + BRIEF_ROWS)
    assert evening_run.brief_settings(path) == evening_run.BriefSettings("https://brt-agent.example.a.run.app", 330, 3, 10)
    assert settings(path) == Settings("", 60, (5,))  # the brief's rows change nothing for scoring


@pytest.mark.parametrize("body, message", [
    (BRIEF_ROWS.replace("https://", "http://"), "agent_url must be an https:// URL"),
    (BRIEF_ROWS.replace("agent_timeout_seconds,330", "agent_timeout_seconds,soon"), "agent_timeout_seconds must be a whole number"),
    (BRIEF_ROWS.replace("brief_calls_per_request,3", "brief_calls_per_request,0"), "brief_calls_per_request must be 1 or more"),
    (BRIEF_ROWS.replace("brief_calls_per_evening,10", "brief_calls_per_evening,0"), "brief_calls_per_evening must be 1 or more"),
    ("agent_url,,,\n", r"missing settings \['agent_timeout_seconds', 'brief_calls_per_request', 'brief_calls_per_evening'\]"),
])
def test_bad_brief_settings_are_named(tmp_path, body, message):
    with pytest.raises(SettingsError, match=message):
        evening_run.brief_settings(write(tmp_path, body))


@pytest.mark.parametrize("value, expected", [("1", True), (" 1 ", True), ("0", False), ("", False), ("true", False)])
def test_live_only_where_the_vm_sets_it(monkeypatch, value, expected):
    monkeypatch.setenv(evening_run.LIVE_ENV, value)
    assert live() is expected


def test_not_live_without_the_variable(monkeypatch):
    monkeypatch.delenv(evening_run.LIVE_ENV, raising=False)
    assert live() is False


RESULT = {
    "forecast_date": "2026-11-26",
    "flagged": ["Dorchester", "Roxbury", "Mattapan"],
    "units": 24,
    "model_version": "1",
    "model_run_id": "3f9a1c07d2e84b56a0c1e7d94b2f6a85",
    "data_version": "sha256:7ea796239d5557bf9a541595d7950b1e8d5bd5d1ae2b1cd07c2ed3e8c5a1faa4",
    "forecast_uri": "gs://boston-resilience-twin-data/forecasts/2026-11-26.parquet",
}
STARTED = datetime(2026, 11, 25, 23, 5, 12, tzinfo=timezone.utc)  # 18:05 in Boston (EST)


def test_the_summary_has_the_date_the_flags_the_model_and_the_run_time():
    text = evening_run.summary_text(RESULT, STARTED, STARTED + timedelta(minutes=38, seconds=20))
    assert text == (
        "Forecast for Thu 2026-11-26: 3 of 24 neighborhoods flagged: Dorchester, Roxbury, Mattapan.\n"
        "Model version 1 (MLflow run 3f9a1c07), data version sha256:7ea79623...\n"
        "The evening run started at 18:05 Boston time and took 38 min.\n"
        "gs://boston-resilience-twin-data/forecasts/2026-11-26.parquet"
    )


def test_a_quiet_evening_flags_none():
    text = evening_run.summary_text({**RESULT, "flagged": []}, STARTED, STARTED)
    assert text.startswith("Forecast for Thu 2026-11-26: 0 of 24 neighborhoods flagged.\n")
    assert "took 0 min" in text


def test_the_start_time_is_boston_time_in_summer_too():
    started = datetime(2026, 7, 1, 22, 5, tzinfo=timezone.utc)  # 18:05 EDT
    text = evening_run.summary_text({**RESULT, "forecast_date": "2026-07-02"}, started, started + timedelta(minutes=30))
    assert "started at 18:05 Boston time and took 30 min" in text
