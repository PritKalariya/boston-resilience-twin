"""The data bucket through the Cloud Storage JSON API, with google-auth's AuthorizedSession.

There is no storage client library: Serving/src/serving/forecasts.py reads the bucket the same way. On Cloud
Run the session's credentials are the agent service account's, which holds roles/storage.objectViewer on the
bucket and roles/storage.objectUser on forecasts/*.brief.json only (ADR-037). Objects are addressed by their
path in the bucket (`forecasts/2026-11-26.parquet`), or by their full gs:// URI as the brief's claims cite them.

A missing object raises NotFound. Anything else that stops a call (no credentials, a refusal, a 5xx, a lost
connection) raises StorageError, whose message names the call and its status but never a token.
"""

from __future__ import annotations

import json
import secrets
from urllib.parse import quote

import requests
from google.auth.exceptions import GoogleAuthError

API = "https://storage.googleapis.com/storage/v1"
UPLOAD_API = "https://storage.googleapis.com/upload/storage/v1"
# One scope for both APIs the service calls: Cloud Storage and Vertex AI.
SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
TIMEOUT_SECONDS = 30


class NotFound(Exception):
    """No object at the path."""


class StorageError(Exception):
    """The bucket could not be read or written; the message names the call and why."""


def default_session():
    """An authorized requests session from Application Default Credentials."""
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credentials, _ = google.auth.default(scopes=list(SCOPES))
    return AuthorizedSession(credentials)


class Bucket:
    def __init__(self, name: str, session):
        self.name = name
        self.session = session

    def uri(self, path: str) -> str:
        return f"gs://{self.name}/{path}"

    def path_of(self, uri: str) -> str:
        """The path of a gs:// URI in this bucket. A URI in another bucket is refused, not followed."""
        prefix = f"gs://{self.name}/"
        if not uri.startswith(prefix) or len(uri) == len(prefix):
            raise StorageError(f"{uri} is not an object in gs://{self.name}")
        return uri[len(prefix):]

    def _object_url(self, path: str) -> str:
        return f"{API}/b/{quote(self.name, safe='')}/o/{quote(path, safe='')}"

    def _call(self, what: str, path: str, method: str, url: str, **kwargs) -> requests.Response:
        try:
            response = self.session.request(method, url, timeout=TIMEOUT_SECONDS, **kwargs)
        except (requests.RequestException, GoogleAuthError) as exc:
            raise StorageError(f"{what} {self.uri(path)} failed: {type(exc).__name__}") from None
        if response.status_code == 404:
            raise NotFound(f"{self.uri(path)} does not exist")
        if response.status_code != 200:
            raise StorageError(f"{what} {self.uri(path)} failed with status {response.status_code}")
        return response

    def read(self, path: str) -> bytes:
        return self._call("reading", path, "GET", self._object_url(path) + "?alt=media").content

    def read_uri(self, uri: str) -> bytes:
        """The bytes of a gs:// URI in this bucket; the reader the critic is given (ADR-044, decision 6)."""
        return self.read(self.path_of(uri))

    def list(self, prefix: str) -> list[str]:
        """The names of the objects directly under prefix: the delimiter leaves out deeper folders, such as
        monitoring/decisions/."""
        names, params = [], {"prefix": prefix, "delimiter": "/", "fields": "items(name),nextPageToken"}
        while True:
            try:
                response = self._call("listing", prefix, "GET", f"{API}/b/{quote(self.name, safe='')}/o", params=params)
            except NotFound:  # the bucket itself is missing: an empty prefix is a 200 with no items
                raise StorageError(f"listing {self.uri(prefix)} failed with status 404") from None
            try:
                page = response.json()
                names.extend(item["name"] for item in page.get("items", []))
            except (ValueError, KeyError, TypeError, AttributeError):
                raise StorageError(f"listing {self.uri(prefix)} gave an answer that is not a list of objects") from None
            token = page.get("nextPageToken")
            if not token:
                return names
            params = {**params, "pageToken": token}

    def write(self, path: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None:
        """Create or replace one object with its custom metadata, in one multipart upload."""
        boundary = f"brt-agent-{secrets.token_hex(16)}"
        head = json.dumps({"name": path, "contentType": content_type, "metadata": metadata}).encode("utf-8")
        body = b"".join([
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("ascii"), head, b"\r\n",
            f"--{boundary}\r\nContent-Type: {content_type}\r\n\r\n".encode("ascii"), data, b"\r\n",
            f"--{boundary}--\r\n".encode("ascii"),
        ])
        try:
            self._call("writing", path, "POST", f"{UPLOAD_API}/b/{quote(self.name, safe='')}/o",
                       params={"uploadType": "multipart"}, data=body,
                       headers={"Content-Type": f"multipart/related; boundary={boundary}"})
        except NotFound:  # an upload is a 404 only when the bucket is missing
            raise StorageError(f"writing {self.uri(path)} failed with status 404") from None
