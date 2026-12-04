"""monitoring.model (#169): the checks before the served model is unpickled, and its scoring."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from builders import FIXED_TRAIN_END, RUN_ID, THRESHOLD, model_folder

from monitoring import data, model
from monitoring.contracts import ContractError


@pytest.fixture(scope="module")
def saved(tmp_path_factory):
    return model_folder(tmp_path_factory.mktemp("model"))


@pytest.fixture
def folder(saved, tmp_path):
    import shutil

    copy = tmp_path / "model"
    shutil.copytree(saved, copy)
    return copy


def edit_metadata(folder, **changes):
    path = folder / "metadata.json"
    metadata = json.loads(path.read_text())
    metadata.update(changes)
    path.write_text(json.dumps(metadata))


def test_loads_and_scores(saved):
    served = model.load(saved, RUN_ID)
    assert served.features == tuple(data.model_inputs())
    assert served.threshold == THRESHOLD
    frame = pd.DataFrame([{name: 1.0 for name in served.features}] * 3)
    scores = model.probabilities(served, frame)
    assert scores.shape == (3,)
    assert ((scores >= 0) & (scores <= 1)).all()


def test_the_train_window_end_comes_from_metadata(saved, folder):
    assert model.load(saved, RUN_ID).train_end == FIXED_TRAIN_END
    edit_metadata(folder, windows={"train": {"start": "2015-01-01", "end": "2025-10-24"}})
    assert str(model.load(folder, RUN_ID).train_end) == "2025-10-24"


@pytest.mark.parametrize("windows", [None, {}, {"train": {"start": "2015-01-01"}}, {"train": {"end": "soon"}}])
def test_metadata_without_a_train_window_end_is_refused(folder, windows):
    edit_metadata(folder, windows=windows)
    with pytest.raises(ContractError, match="records no train window end"):
        model.load(folder, RUN_ID)


def test_a_changed_model_file_is_refused_before_loading(folder):
    (folder / "model.joblib").write_bytes(b"not the model")
    with pytest.raises(ContractError, match="model.joblib is sha256:"):
        model.load(folder, RUN_ID)


def test_a_model_from_another_run_is_refused(folder):
    with pytest.raises(ContractError, match="issued by run 'other'"):
        model.load(folder, "other")


def test_a_threshold_that_differs_from_the_embedded_one_is_refused(folder):
    edit_metadata(folder, threshold=0.9)
    with pytest.raises(ContractError, match="embedded threshold"):
        model.load(folder, RUN_ID)


@pytest.mark.parametrize("metadata", ["{not json", json.dumps({"files": {}}), json.dumps([])])
def test_unreadable_or_incomplete_metadata(folder, metadata):
    (folder / "metadata.json").write_text(metadata)
    with pytest.raises(ContractError):
        model.load(folder, RUN_ID)


def test_a_missing_model_file(folder):
    (folder / "model.joblib").unlink()
    with pytest.raises(ContractError, match="model.joblib"):
        model.load(folder, RUN_ID)


def test_a_pickle_that_is_not_a_model(folder):
    import hashlib

    import joblib

    joblib.dump({"not": "a model"}, folder / "model.joblib")
    edit_metadata(folder, files={"model.joblib": "sha256:" + hashlib.sha256((folder / "model.joblib").read_bytes()).hexdigest()})
    with pytest.raises(ContractError, match="cannot be loaded"):
        model.load(folder, RUN_ID)


def test_rows_without_the_model_inputs(saved):
    with pytest.raises(ContractError, match="lack the model's inputs"):
        model.probabilities(model.load(saved, RUN_ID), pd.DataFrame({"day_of_week": [1]}))
