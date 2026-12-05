"""brief.csv and feature_labels.csv load as committed, and a bad setting stops the service with one line."""

import csv
import json
import re
import shutil

import pyarrow.parquet as pq
import pytest
from conftest import CONFIG, FIXTURES, PROJECT, SCHEMAS

from agents.config import ConfigError, from_env, load


def test_the_committed_settings_load(settings):
    assert settings.data_bucket == "boston-resilience-twin-data"
    assert (settings.gemini_model, settings.gemini_location, settings.gemini_thinking_level) == (
        "gemini-3.8-flash", "global", "LOW")
    assert settings.max_calls_per_request == 3
    assert settings.monitoring_window == "30d"
    assert dict(settings.decimals) == {"probability": 2, "threshold": 3, "ratio": 1, "amount": 1, "gust": 1,
                                       "count": 0, "health": 2}
    assert settings.ratios_per_unit == 1
    assert settings.wind_advisory_gust_mph == 46
    assert {"because", "due to", "driven by", "leads to"} <= set(settings.cause_words)
    assert settings.schema_path == SCHEMAS / "agent-brief.schema.json"


def test_every_labeled_input_is_a_model_input_the_brief_may_name(settings):
    schema = json.loads((SCHEMAS / "agent-brief.schema.json").read_text(encoding="utf-8"))
    allowed = set(schema["$defs"]["feature"]["enum"])
    columns = set(pq.read_schema(FIXTURES / "forecast-rows" / "2026-11-25" / "features.parquet").names)
    assert [label.feature for label in settings.labels if label.feature not in allowed | columns] == []
    assert [label.feature for label in settings.labels if label.feature not in columns] == []


def test_the_kinds_cover_the_rule(settings):
    assert settings.features("ratio") == ("snow_ice_rel_last", "snow_ice_rel3", "snow_ice_rel7", "snow_ice_rel28",
                                          "tree_rel_last", "tree_rel3", "tree_rel7", "tree_rel28")
    assert settings.features("count") == ("alert_snow_ice_count", "alert_tree_count", "alert_flooding_count")
    assert settings.features("amount") == ("wx_precip_mm", "wx_snowfall_mm")
    assert settings.features("gust") == ("wx_gust_max_ms",)
    # A yes-or-no warning flag would show as a bare 1, which reads as a count: never an association.
    assert not [label for label in settings.labels if label.feature.endswith("_warning")]


def test_no_label_has_a_digit(settings):
    assert [label.label for label in settings.labels if re.search(r"\d", label.label)] == []


def test_label_lookup(settings):
    assert settings.label("wx_precip_mm").kind == "amount"
    with pytest.raises(KeyError):
        settings.label("static_density")


def copy_config(tmp_path):
    folder = tmp_path / "config"
    shutil.copytree(CONFIG, folder)
    return folder


def set_value(folder, name, value):
    path = folder / "brief.csv"
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        if row["setting"] == name:
            row["value"] = value
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["setting", "value", "options", "note"])
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize("name,value,message", [
    ("gemini_thinking_level", "MINIMAL", "must be one of LOW, MEDIUM, HIGH"),
    ("max_calls_per_request", "0", "must be at least 1"),
    ("gemini_timeout_seconds", "0", "must be above 0"),
    ("decimals_probability", "7", "at most 6"),
    ("monitoring_window", "90d", "must be one of 7d, 30d"),
    ("gemini_location", "US East", "not a valid value"),
    ("data_bucket", "Bad_Bucket!", "not a valid value"),
    ("gemini_model", "Gemini Flash", "not a valid value"),
    ("max_text_chars", "many", "not a whole number"),
    ("wind_advisory_gust_mph", "fast", "not a number"),
    ("cause_words", " ; ", "cause_words is empty"),
])
def test_a_bad_setting_is_refused(tmp_path, name, value, message):
    folder = copy_config(tmp_path)
    set_value(folder, name, value)
    with pytest.raises(ConfigError, match=re.escape(message)):
        load(folder, PROJECT, SCHEMAS)


def test_a_missing_or_unknown_setting_is_refused(tmp_path):
    folder = copy_config(tmp_path)
    lines = (folder / "brief.csv").read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if not line.startswith("ratios_per_unit,")] + ["temperature,0.2,,"]
    (folder / "brief.csv").write_text("\n".join(kept) + "\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"missing \['ratios_per_unit'\] and has unknown settings \['temperature'\]"):
        load(folder, PROJECT, SCHEMAS)


@pytest.mark.parametrize("row,message", [
    ("wx_tmax_c,amount,forecast high of 30 degrees", "has a digit"),
    ("wx_tmax_c,heat,forecast high temperature", "kind 'heat'"),
    ("wx_precip_mm,amount,again", "twice or not at all"),
    (",amount,no feature", "twice or not at all"),
])
def test_a_bad_label_is_refused(tmp_path, row, message):
    folder = copy_config(tmp_path)
    with (folder / "feature_labels.csv").open("a", encoding="utf-8") as handle:
        handle.write(row + "\n")
    with pytest.raises(ConfigError, match=re.escape(message)):
        load(folder, PROJECT, SCHEMAS)


def test_a_labels_file_with_no_input_or_wrong_columns_is_refused(tmp_path):
    folder = copy_config(tmp_path)
    (folder / "feature_labels.csv").write_text("feature,kind,label\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="lists no input"):
        load(folder, PROJECT, SCHEMAS)
    (folder / "feature_labels.csv").write_text("feature,label\nwx_precip_mm,rain\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="has columns"):
        load(folder, PROJECT, SCHEMAS)


def test_a_missing_folder_or_schema_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load(tmp_path / "nowhere", PROJECT, SCHEMAS)
    with pytest.raises(ConfigError, match="SCHEMAS_DIR must hold the contract schemas"):
        load(CONFIG, PROJECT, tmp_path)


@pytest.mark.parametrize("project", ["", "Project_2", "p2"])
def test_the_project_must_be_a_project_id(project):
    with pytest.raises(ConfigError, match="GEMINI_PROJECT"):
        load(CONFIG, project, SCHEMAS)


def test_from_env_reads_the_three_variables():
    settings = from_env({"GEMINI_PROJECT": PROJECT, "AGENT_CONFIG_DIR": str(CONFIG), "SCHEMAS_DIR": str(SCHEMAS)})
    assert settings.gemini_project == PROJECT
    with pytest.raises(ConfigError, match="GEMINI_PROJECT is ''"):
        from_env({"AGENT_CONFIG_DIR": str(CONFIG), "SCHEMAS_DIR": str(SCHEMAS)})
