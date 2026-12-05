"""Everything but the text: flagged, the association rule, model health, claims and facts."""

import json
from datetime import date

import pytest
from conftest import BUCKET, DATA_VERSION, DAY, FORECAST, MODEL_VERSION, ROWS_URI, monitoring_file, with_settings

from agents import inputs
from agents.brief import MPS_PER_MPH, associations, build, display
from agents.inputs import BadInput

FORECAST_URI = f"gs://{BUCKET}/{FORECAST}"


def draft_of(bucket, settings):
    return build(inputs.load(bucket, DAY, DATA_VERSION, MODEL_VERSION), settings)


def test_the_fixture_draft(bucket, settings):
    draft = draft_of(bucket, settings)
    assert draft.flagged == [
        {"unit": "Dorchester", "probability": 0.1873, "associations": [
            {"feature": "tree_rel7", "value": 2.37}, {"feature": "alert_tree_count", "value": 1},
            {"feature": "wx_precip_mm", "value": 4.2}]},
        {"unit": "Roxbury", "probability": 0.1421, "associations": [
            {"feature": "tree_rel_last", "value": 1.92}, {"feature": "alert_tree_count", "value": 1},
            {"feature": "wx_precip_mm", "value": 4.2}]},
        {"unit": "Mattapan", "probability": 0.096, "associations": [
            {"feature": "tree_rel28", "value": 1.58}, {"feature": "alert_tree_count", "value": 1},
            {"feature": "wx_precip_mm", "value": 4.2}]},
    ]
    # The gust, 14.8 m/s (33 mph), is under the Wind Advisory's 46 mph, so it goes with no flag.
    assert [(c["id"], c["display"], c["source"]["field"]) for c in draft.claims] == [
        ("c1", "0.096", "threshold"), ("c2", "0.19", "probability"), ("c3", "2.4", "tree_rel7"),
        ("c4", "1", "alert_tree_count"), ("c5", "4.2", "wx_precip_mm"), ("c6", "0.14", "probability"),
        ("c7", "1.9", "tree_rel_last"), ("c8", "1", "alert_tree_count"), ("c9", "4.2", "wx_precip_mm"),
        ("c10", "0.10", "probability"), ("c11", "1.6", "tree_rel28"), ("c12", "1", "alert_tree_count"),
        ("c13", "4.2", "wx_precip_mm")]
    assert draft.claims[0]["source"] == {"file": FORECAST_URI, "field": "threshold",
                                         "row": {"unit": "Dorchester", "date": "2026-11-26"}}
    assert draft.claims[2]["source"] == {"file": ROWS_URI, "field": "tree_rel7",
                                         "row": {"unit": "Dorchester", "date": "2026-11-26"}}
    assert (draft.forecast_date, draft.model_version, draft.data_version) == ("2026-11-26", MODEL_VERSION, DATA_VERSION)


def test_the_draft_knows_every_neighborhood_and_each_claims_key(bucket, settings):
    draft = draft_of(bucket, settings)
    assert len(draft.units) == 24 and draft.units == tuple(sorted(draft.units))
    assert {"Dorchester", "West Roxbury", "South Boston Waterfront"} <= set(draft.units)
    # Roxbury's and Mattapan's alert counts and rain (c8, c9, c12, c13) are Dorchester's facts {f4} and {f5}.
    assert draft.key_of == {"c1": "f1", "c2": "f2", "c3": "f3", "c4": "f4", "c5": "f5", "c6": "f6", "c7": "f7",
                            "c8": "f4", "c9": "f5", "c10": "f8", "c11": "f9", "c12": "f4", "c13": "f5"}
    displays = {fact.key: fact.display for fact in draft.facts}
    assert all(displays[draft.key_of[claim["id"]]] == claim["display"] for claim in draft.claims)


def test_a_value_shared_by_neighborhoods_is_one_fact(bucket, settings):
    facts = {fact.display: fact for fact in draft_of(bucket, settings).facts}
    assert [fact.key for fact in draft_of(bucket, settings).facts] == [f"f{n}" for n in range(1, 10)]
    assert facts["4.2"].label.startswith("Dorchester, Roxbury and Mattapan: forecast precipitation")
    assert facts["1"].label.startswith("Dorchester, Roxbury and Mattapan: National Weather Service wind")
    assert facts["0.19"].label.startswith("Dorchester: the probability")
    assert facts["0.096"].label.startswith("the model's threshold")
    # Mattapan's probability is the threshold, shown at its own decimals: two facts, two numbers.
    assert facts["0.10"].label.startswith("Mattapan: the probability")


def test_health_is_no_data_before_the_first_monitoring_file(bucket, settings):
    draft = draft_of(bucket, settings)
    assert draft.model_health == {name: {"value": None, "reason": "no data"} for name in ("f1", "recall", "fairness_gap")}
    assert not [c for c in draft.claims if "monitoring" in c["source"]["file"]]
    assert draft.unmeasured == ("model health (F-score, recall and fairness gap): not measured yet, as no forecast "
                                "has been graded yet",)


def test_sparse_health_is_copied_and_not_claimed(bucket, settings):
    bucket.files["monitoring/2026-11-26.json"] = monitoring_file("2026-11-27.json")
    draft = draft_of(bucket, settings)
    assert draft.model_health == {name: {"value": None, "reason": "insufficient data"}
                                  for name in ("f1", "recall", "fairness_gap")}
    assert not [c for c in draft.claims if "monitoring" in c["source"]["file"]]
    assert len(draft.unmeasured) == 3 and all("too few graded surges so far" in n for n in draft.unmeasured)


def test_measured_health_is_copied_and_claimed(bucket, settings):
    bucket.files["monitoring/2026-11-26.json"] = monitoring_file("2026-12-03.json")
    draft = draft_of(bucket, settings)
    assert draft.model_health == {"f1": {"value": 0.4308, "reason": None}, "recall": {"value": 0.7, "reason": None},
                                  "fairness_gap": {"value": 0.2418, "reason": None}}
    uri = f"gs://{BUCKET}/monitoring/2026-11-26.json"
    assert [(c["value"], c["display"], c["source"]) for c in draft.claims[-3:]] == [
        (0.4308, "0.43", {"file": uri, "field": "windows.30d.f1.value", "row": None}),
        (0.7, "0.70", {"file": uri, "field": "windows.30d.recall.value", "row": None}),
        (0.2418, "0.24", {"file": uri, "field": "fairness.gap.value", "row": None})]
    assert draft.unmeasured == ()


def test_the_window_is_a_setting(bucket, settings):
    document = json.loads(monitoring_file("2026-12-03.json"))
    bucket.files["monitoring/2026-11-26.json"] = json.dumps(document).encode()
    draft = draft_of(bucket, with_settings(settings, monitoring_window="7d"))
    assert draft.model_health["f1"] == document["windows"]["7d"]["f1"]
    assert "windows.7d.recall.value" in [c["source"]["field"] for c in draft.claims]


@pytest.mark.parametrize("change,message", [
    (lambda d: d["windows"]["30d"].update(f1={"value": 2, "reason": None}), "not a value from 0 to 1"),
    (lambda d: d["windows"]["30d"].update(recall={"value": None, "reason": "not yet"}), "not a value from 0 to 1"),
    (lambda d: d["windows"]["30d"].update(f1={"value": 0.5, "reason": "insufficient data"}), "not a value from 0 to 1"),
    (lambda d: d["fairness"].pop("gap"), "no metric object at fairness.gap"),
    (lambda d: d["windows"].pop("30d"), "no metric object at windows.30d.f1"),
])
def test_a_monitoring_metric_that_breaks_its_contract_is_refused(bucket, settings, change, message):
    document = json.loads(monitoring_file("2026-12-03.json"))
    change(document)
    bucket.files["monitoring/2026-11-26.json"] = json.dumps(document).encode()
    with pytest.raises(BadInput, match=message):
        draft_of(bucket, settings)


ROW = {"snow_ice_rel_last": 0.9, "snow_ice_rel3": 1.04, "snow_ice_rel7": None, "snow_ice_rel28": float("nan"),
       "tree_rel_last": 1.06, "tree_rel3": 1.5, "tree_rel7": 1.5, "tree_rel28": 0.7,
       "alert_snow_ice_count": 0, "alert_tree_count": 2, "alert_flooding_count": None,
       "wx_precip_mm": 0.04, "wx_snowfall_mm": 0.06, "wx_gust_max_ms": 14.8}


def picked(row, settings):
    return [(feature, value) for feature, value, _ in associations(row, settings)]


def test_the_association_rule(settings):
    # tree_rel3 and tree_rel7 tie at 1.5: the label file's order breaks it. 0.04 mm shows as 0.0: no rain.
    assert picked(ROW, settings) == [("tree_rel3", 1.5), ("alert_tree_count", 2), ("wx_snowfall_mm", 0.06)]
    assert picked(ROW, with_settings(settings, ratios_per_unit=3)) == [
        ("tree_rel3", 1.5), ("tree_rel7", 1.5), ("tree_rel_last", 1.06), ("alert_tree_count", 2),
        ("wx_snowfall_mm", 0.06)]
    assert picked(ROW, with_settings(settings, ratios_per_unit=0))[0] == ("alert_tree_count", 2)


def test_a_ratio_shown_as_one_is_not_named(settings):
    # 1.04 shows as 1.0, the neighborhood's usual level; 1.06 shows as 1.1.
    row = {**ROW, "tree_rel3": 1.04, "tree_rel7": 1.04, "tree_rel_last": 1.04}
    assert [f for f, _ in picked(row, with_settings(settings, ratios_per_unit=9)) if "_rel" in f] == []


def test_the_gust_is_named_from_the_wind_advisory_criterion(settings):
    cut = 46 * MPS_PER_MPH
    assert ("wx_gust_max_ms", cut) in picked({**ROW, "wx_gust_max_ms": cut}, settings)
    assert "wx_gust_max_ms" not in dict(picked({**ROW, "wx_gust_max_ms": cut - 0.01}, settings))
    assert ("wx_gust_max_ms", 14.8) in picked(ROW, with_settings(settings, wind_advisory_gust_mph=33))


def test_inputs_without_a_value_are_never_named(settings):
    row = {name: None for name in ROW} | {"tree_rel7": float("nan"), "alert_tree_count": True}
    assert picked(row, settings) == []


def test_nothing_flagged_still_shows_the_threshold(settings):
    forecast = inputs.Forecast(uri=FORECAST_URI, forecast_date=DAY, as_of=date(2026, 11, 25), threshold=0.096,
                               model_version="1", data_version=DATA_VERSION,
                               rows=({"unit": "Roxbury", "probability": 0.05, "prediction": 0},
                                     {"unit": "Allston", "probability": 0.01, "prediction": 0}))
    draft = build(inputs.Inputs(forecast=forecast, rows_uri=ROWS_URI, rows={}, monitoring=None), settings)
    assert draft.flagged == []
    assert [(c["id"], c["display"], c["source"]["row"]) for c in draft.claims] == [
        ("c1", "0.096", {"unit": "Allston", "date": "2026-11-26"})]
    assert [fact.key for fact in draft.facts] == ["f1"]


def test_two_neighborhoods_at_one_probability_share_a_fact(settings):
    forecast = inputs.Forecast(uri=FORECAST_URI, forecast_date=DAY, as_of=date(2026, 11, 25), threshold=0.1,
                               model_version="1", data_version=DATA_VERSION,
                               rows=({"unit": "Roxbury", "probability": 0.2, "prediction": 1},
                                     {"unit": "Allston", "probability": 0.2, "prediction": 1}))
    rows = {unit: {} for unit in ("Roxbury", "Allston")}
    draft = build(inputs.Inputs(forecast=forecast, rows_uri=ROWS_URI, rows=rows, monitoring=None), settings)
    assert [c["id"] for c in draft.claims] == ["c1", "c2", "c3"]
    assert [fact.label.split(":")[0] for fact in draft.facts] == ["the model's threshold", "Allston and Roxbury"]


def test_the_document_has_the_contract_order_and_is_a_copy(bucket, settings):
    draft = draft_of(bucket, settings)
    document = draft.document("the text")
    assert list(document) == ["contract", "forecast_date", "model_version", "data_version", "flagged",
                              "model_health", "text", "claims"]
    assert document["contract"] == "brief/v1" and document["text"] == "the text"
    document["claims"][0]["value"] = 0.5
    document["flagged"][0]["associations"].clear()
    assert draft.claims[0]["value"] == 0.096 and draft.flagged[0]["associations"]


@pytest.mark.parametrize("value,decimals,shown", [(1, 0, "1"), (0.096, 3, "0.096"), (0.096, 2, "0.10"),
                                                  (0.1873, 2, "0.19"), (2.37, 1, "2.4"), (0.7, 2, "0.70")])
def test_display(value, decimals, shown):
    assert display(value, decimals) == shown
