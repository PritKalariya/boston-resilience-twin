"""The Cloud Storage JSON API calls, against a fake session: what is sent, and how each answer is read."""

import json

import pytest
import requests
from conftest import BUCKET
from google.auth.exceptions import RefreshError

from agents import bucket as storage
from agents.bucket import Bucket, NotFound, StorageError


class FakeResponse:
    def __init__(self, status=200, content=b"", payload=None):
        self.status_code = status
        self.content = content
        self.payload = payload

    def json(self):
        if self.payload is None:
            raise ValueError("not JSON")
        return self.payload


class FakeSession:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def request(self, method, url, timeout=None, **kwargs):
        self.calls.append({"method": method, "url": url, "timeout": timeout, **kwargs})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_read_gets_the_object_media():
    session = FakeSession(FakeResponse(content=b"bytes"))
    assert Bucket(BUCKET, session).read("forecasts/2026-11-26.parquet") == b"bytes"
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == ("https://storage.googleapis.com/storage/v1/b/boston-resilience-twin-data/o/"
                           "forecasts%2F2026-11-26.parquet?alt=media")
    assert call["timeout"] == storage.TIMEOUT_SECONDS


@pytest.mark.parametrize("answer,error,message", [
    (FakeResponse(404), NotFound, "gs://boston-resilience-twin-data/x.json does not exist"),
    (FakeResponse(403), StorageError, "reading gs://boston-resilience-twin-data/x.json failed with status 403"),
    (requests.ConnectionError("down"), StorageError, "failed: ConnectionError"),
    (RefreshError("no token"), StorageError, "failed: RefreshError"),
])
def test_read_failures(answer, error, message):
    with pytest.raises(error, match=message):
        Bucket(BUCKET, FakeSession(answer)).read("x.json")


def test_read_uri_reads_only_this_bucket():
    session = FakeSession(FakeResponse(content=b"rows"))
    store = Bucket(BUCKET, session)
    assert store.read_uri(f"gs://{BUCKET}/dvc/files/md5/9c/abc") == b"rows"
    assert session.calls[0]["url"].endswith("/o/dvc%2Ffiles%2Fmd5%2F9c%2Fabc?alt=media")
    for uri in ("gs://another-bucket/forecasts/x.parquet", f"gs://{BUCKET}/", "forecasts/x.parquet"):
        with pytest.raises(StorageError, match="is not an object in"):
            store.read_uri(uri)


def test_list_follows_the_pages_and_keeps_to_one_level():
    session = FakeSession(
        FakeResponse(payload={"items": [{"name": "monitoring/2026-11-27.json"}], "nextPageToken": "next"}),
        FakeResponse(payload={"items": [{"name": "monitoring/2026-11-28.json"}]}),
    )
    assert Bucket(BUCKET, session).list("monitoring/") == ["monitoring/2026-11-27.json", "monitoring/2026-11-28.json"]
    first, second = session.calls
    assert first["url"] == "https://storage.googleapis.com/storage/v1/b/boston-resilience-twin-data/o"
    assert first["params"] == {"prefix": "monitoring/", "delimiter": "/", "fields": "items(name),nextPageToken"}
    assert second["params"]["pageToken"] == "next"
    assert Bucket(BUCKET, FakeSession(FakeResponse(payload={}))).list("monitoring/") == []


@pytest.mark.parametrize("answer,message", [
    (FakeResponse(404), "failed with status 404"),
    (FakeResponse(500), "failed with status 500"),
    (FakeResponse(payload=None), "not a list of objects"),
    (FakeResponse(payload={"items": [{"id": "no name"}]}), "not a list of objects"),
])
def test_list_failures(answer, message):
    with pytest.raises(StorageError, match=message):
        Bucket(BUCKET, FakeSession(answer)).list("monitoring/")


def test_write_uploads_the_object_with_its_metadata_in_one_request():
    session = FakeSession(FakeResponse(payload={"name": "forecasts/2026-11-26.brief.json"}))
    data = b'{"contract": "brief/v1"}\n'
    Bucket(BUCKET, session).write("forecasts/2026-11-26.brief.json", data, "application/json",
                                  {"critic": "pass", "model_calls": "1"})
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://storage.googleapis.com/upload/storage/v1/b/boston-resilience-twin-data/o"
    assert call["params"] == {"uploadType": "multipart"}
    boundary = call["headers"]["Content-Type"].removeprefix("multipart/related; boundary=")
    assert boundary.startswith("brt-agent-")
    parts = call["data"].split(f"--{boundary}".encode())
    assert parts[0] == b"" and parts[-1] == b"--\r\n"
    head = json.loads(parts[1].split(b"\r\n\r\n", 1)[1])
    assert head == {"name": "forecasts/2026-11-26.brief.json", "contentType": "application/json",
                    "metadata": {"critic": "pass", "model_calls": "1"}}
    assert parts[2] == b"\r\nContent-Type: application/json\r\n\r\n" + data + b"\r\n"


@pytest.mark.parametrize("status", [403, 404])
def test_a_refused_write_is_a_storage_error(status):
    with pytest.raises(StorageError, match=f"writing gs://{BUCKET}/forecasts/x.brief.json failed with status {status}"):
        Bucket(BUCKET, FakeSession(FakeResponse(status))).write("forecasts/x.brief.json", b"{}", "application/json", {})


def test_default_session_uses_application_default_credentials(monkeypatch):
    import google.auth

    seen = {}

    def fake_default(scopes):
        seen["scopes"] = scopes
        return object(), "brt-project-two"

    monkeypatch.setattr(google.auth, "default", fake_default)
    session = storage.default_session()
    assert seen["scopes"] == ["https://www.googleapis.com/auth/cloud-platform"]
    assert type(session).__name__ == "AuthorizedSession"
