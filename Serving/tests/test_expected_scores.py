"""Serving/scripts/expected_scores.py (#166, ADR-042): the fixture scored the reload check's way, with the real saved
model. Its answer is the oracle the smoke test compares the service with, so the two are compared here, on a real
LightGBM model, to the 1e-9 the smoke test enforces."""

from __future__ import annotations

import json

import expected_scores
import joblib
from conftest import SCHEMAS


def schema() -> dict:
    return json.loads((SCHEMAS / "predict-request.schema.json").read_text(encoding="utf-8"))


def test_the_scores_equal_the_services_answer_to_1e_9(served, model_dir, body):
    answer = served.post("/predict", json=body).json()["predictions"]
    model = joblib.load(model_dir / "model.joblib")
    scored = expected_scores.score(model, body, expected_scores.dtypes_of(schema()))
    assert [s["unit"] for s in scored] == [p["unit"] for p in answer]
    assert max(abs(s["probability"] - p["probability"]) for s, p in zip(scored, answer)) <= 1e-9


def test_a_null_input_is_a_nan_float_not_an_object_column(served, model_dir, body):
    body["rows"][0]["snow_ice_rel3"] = None
    model = joblib.load(model_dir / "model.joblib")
    answer = served.post("/predict", json=body).json()["predictions"]
    scored = expected_scores.score(model, body, expected_scores.dtypes_of(schema()))
    assert abs(scored[0]["probability"] - answer[0]["probability"]) <= 1e-9


def test_integer_inputs_are_int64_and_the_rest_float64():
    dtypes = expected_scores.dtypes_of(schema())
    assert dtypes["month"] == "int64" and dtypes["alert_tree_count"] == "int64"
    assert dtypes["static_population"] == "float64" and dtypes["wx_precip_mm"] == "float64"


def test_main_writes_only_the_out_file(model_dir, body, tmp_path, capsys):
    request = tmp_path / "request.json"
    request.write_text(json.dumps(body), encoding="utf-8")
    out = tmp_path / "expected.json"
    code = expected_scores.main(["--model", str(model_dir / "model.joblib"), "--request", str(request),
                                 "--schema", str(SCHEMAS / "predict-request.schema.json"), "--out", str(out)])
    assert code == 0 and "scored 24 rows" in capsys.readouterr().out
    written = json.loads(out.read_text(encoding="utf-8"))["predictions"]
    assert [w["unit"] for w in written] == [r["unit"] for r in body["rows"]]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["expected.json", "request.json"]


def test_a_model_input_the_schema_has_no_dtype_for_stops_the_scorer(model_dir, body):
    import pytest

    model = joblib.load(model_dir / "model.joblib")
    dtypes = expected_scores.dtypes_of(schema())
    del dtypes["month"]
    with pytest.raises(SystemExit, match="no dtype"):
        expected_scores.score(model, body, dtypes)
