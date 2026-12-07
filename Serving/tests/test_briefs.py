"""GET /briefs/{date} on brt-web (#239): the brief of a forecast date, as the agent service stored it."""

import json
import shutil

import pytest

from conftest import FIXTURES
from serving import forecasts

BRIEF = FIXTURES / "forecasts" / "2026-11-26.brief.json"


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "forecasts"
    folder.mkdir()
    shutil.copy(BRIEF, folder / "2026-11-26.brief.json")
    return folder


def test_a_brief_is_the_stored_file_unchanged(make_client, folder):
    response = make_client("web", forecasts_root=str(folder)).get("/briefs/2026-11-26")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.content == BRIEF.read_bytes()


@pytest.mark.parametrize("date", ["2026-13-01", "2026-02-30", "26-11-26", "tomorrow", "2026-W48-4", "２026-11-26"])
def test_a_bad_date_is_422_and_reads_nothing(make_client, folder, date, monkeypatch):
    def no_read(*args):
        raise AssertionError("a bad date must not read a file")

    monkeypatch.setattr(forecasts, "read", no_read)
    response = make_client("web", forecasts_root=str(folder)).get(f"/briefs/{date}")
    assert response.status_code == 422
    assert response.json()["detail"][0]["path"] == "/date"


def test_a_date_with_no_brief_is_404(make_client, folder):
    response = make_client("web", forecasts_root=str(folder)).get("/briefs/2026-11-27")
    assert response.status_code == 404
    assert response.json() == {"detail": "no brief for 2026-11-27"}


@pytest.mark.parametrize("content,reason", [
    (b"not json", "not readable JSON"),
    (b"\xff\xfe\x00", "not readable JSON"),
    (b'{"contract": "brief/v1", "flagged": NaN}', "not readable JSON"),
    (b"[]", "its contract is not brief/v1"),
    (b'{"contract": "history/v1"}', "its contract is not brief/v1"),
    (b'{"forecast_date": "2026-11-27"}', "its contract is not brief/v1"),
], ids=["not json", "not utf-8", "NaN", "a list", "another contract", "no contract"])
def test_a_file_that_is_not_a_brief_is_500_with_the_reason(make_client, folder, content, reason):
    (folder / "2026-11-27.brief.json").write_bytes(content)
    response = make_client("web", forecasts_root=str(folder)).get("/briefs/2026-11-27")
    assert response.status_code == 500
    assert reason in response.json()["detail"]


def test_a_folder_that_cannot_be_read_is_502(make_client, folder):
    (folder / "2026-11-27.brief.json").mkdir()  # a directory where a file should be
    assert make_client("web", forecasts_root=str(folder)).get("/briefs/2026-11-27").status_code == 502


class Answer:
    def __init__(self, status_code, content=b""):
        self.status_code, self.content = status_code, content


class Session:
    """What AuthorizedSession gives: .get(url, timeout=...), over a few named objects of the-bucket."""

    def __init__(self, objects):
        self.objects, self.urls = objects, []

    def get(self, url, timeout):
        assert timeout > 0
        self.urls.append(url)
        for name, data in self.objects.items():
            if url == f"https://storage.googleapis.com/storage/v1/b/the-bucket/o/{name}?alt=media":
                return Answer(200, data)
        return Answer(404)


def test_a_brief_in_the_bucket_is_read_by_its_name(make_client):
    session = Session({"forecasts%2F2026-11-26.brief.json": BRIEF.read_bytes()})
    client = make_client("web", forecasts_root="gs://the-bucket/forecasts", session_factory=lambda: session)
    assert client.get("/briefs/2026-11-26").content == BRIEF.read_bytes()
    assert client.get("/briefs/2026-11-27").status_code == 404
    assert session.urls == [
        "https://storage.googleapis.com/storage/v1/b/the-bucket/o/forecasts%2F2026-11-26.brief.json?alt=media",
        "https://storage.googleapis.com/storage/v1/b/the-bucket/o/forecasts%2F2026-11-27.brief.json?alt=media",
    ]


def test_a_refused_read_is_502(make_client):
    class Refusing:
        def get(self, url, timeout):
            return Answer(403)

    client = make_client("web", forecasts_root="gs://the-bucket/forecasts", session_factory=Refusing)
    response = client.get("/briefs/2026-11-26")
    assert response.status_code == 502
    assert "forecasts/2026-11-26.brief.json failed with status 403" in response.json()["detail"]


def test_an_unexpected_error_is_500_and_logged_as_a_brief_error(make_client, log_lines):
    class Buggy:
        def get(self, url, timeout):
            raise RuntimeError("secret detail that must not be logged")

    client = make_client("web", forecasts_root="gs://the-bucket/forecasts", session_factory=Buggy)
    response = client.get("/briefs/2026-11-26")
    assert response.status_code == 500 and response.json() == {"detail": "internal error"}
    assert [json.loads(line) for line in log_lines] == [{"event": "brief_error", "exception": "RuntimeError"}]
