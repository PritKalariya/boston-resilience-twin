"""GET /history on brt-web (#239): the history file, as the evening run stored it."""

import json
import shutil

import pytest

from conftest import FIXTURES

HISTORY = FIXTURES / "forecasts" / "history.json"


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "forecasts"
    folder.mkdir()
    return folder


def test_the_history_is_the_stored_file_unchanged(make_client, folder):
    shutil.copy(HISTORY, folder / "history.json")
    response = make_client("web", forecasts_root=str(folder)).get("/history")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.content == HISTORY.read_bytes()
    assert response.json()["contract"] == "history/v1"


def test_no_history_yet_is_404_and_says_who_writes_it(make_client, folder):
    response = make_client("web", forecasts_root=str(folder)).get("/history")
    assert response.status_code == 404
    assert response.json() == {"detail": "no history file yet: the evening run writes it"}


@pytest.mark.parametrize("content", [b"{", b'{"contract": "history/v2"}', b'{"contract": "brief/v1"}', b'"history/v1"'],
                         ids=["not json", "a later version", "another contract", "a string"])
def test_a_file_that_is_not_a_history_file_is_500(make_client, folder, content):
    (folder / "history.json").write_bytes(content)
    response = make_client("web", forecasts_root=str(folder)).get("/history")
    assert response.status_code == 500
    assert "history/v1" in response.json()["detail"]


def test_the_history_in_the_bucket_is_read_by_its_name(make_client):
    urls = []

    class Session:
        def get(self, url, timeout):
            urls.append(url)

            class Answer:
                status_code, content = 200, HISTORY.read_bytes()
            return Answer()

    made = []
    client = make_client("web", forecasts_root="gs://the-bucket/forecasts/",
                         session_factory=lambda: made.append(1) or Session())
    assert client.get("/history").content == HISTORY.read_bytes()
    assert client.get("/history").status_code == 200
    assert len(made) == 1, "one session for every request"
    assert urls[0] == "https://storage.googleapis.com/storage/v1/b/the-bucket/o/forecasts%2Fhistory.json?alt=media"


def test_missing_credentials_are_502(make_client):
    def no_credentials():
        raise RuntimeError("no Application Default Credentials")

    client = make_client("web", forecasts_root="gs://the-bucket/forecasts", session_factory=no_credentials)
    response = client.get("/history")
    assert response.status_code == 502 and "RuntimeError" in response.json()["detail"]


def test_an_unexpected_error_is_500_and_logged_as_a_history_error(make_client, log_lines):
    class Buggy:
        def get(self, url, timeout):
            raise ZeroDivisionError("boom")

    client = make_client("web", forecasts_root="gs://the-bucket/forecasts", session_factory=Buggy)
    response = client.get("/history")
    assert response.status_code == 500 and response.json() == {"detail": "internal error"}
    assert [json.loads(line) for line in log_lines] == [{"event": "history_error", "exception": "ZeroDivisionError"}]
