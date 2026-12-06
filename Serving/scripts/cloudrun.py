"""The Cloud Run Admin API calls that deploy.py and rollout.py share (#166, ADR-038, ADR-042).

One small client, so a test can put a stateful fake behind it, and one place where a revision, its labels, the
tag and the traffic targets are named. It holds no policy: deploy.py decides what to deploy, rollout.py decides
which revision gets traffic.

Names that other files read:
  - TAG: the fixed tag the candidate revision carries. It moves to the new revision on every deploy, so a
    service's candidate URL never changes.
  - VERSION_LABEL and COMMIT_LABEL: the template labels deploy.py sets on every revision (the registry version
    id and the first 12 characters of the commit). rollout.py pairs brt-model and brt-web revisions by them.
  - PREVIOUS_LABEL: the revision that held 100 percent of the traffic when this one was deployed, so a rollback
    can find "the revision that served before".

Only google-auth and requests are needed, through the `api` object (deploy.Api), which raises DeployError.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

RUN_API = "https://run.googleapis.com/v2"
OPERATION_TIMEOUT_SECONDS = 600
POLL_SECONDS = 5

TAG = "candidate"
VERSION_LABEL = "model-version"
COMMIT_LABEL = "git-commit"
PREVIOUS_LABEL = "previous-revision"

TARGET_REVISION = "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION"


class DeployError(Exception):
    """A step that cannot go ahead. `step` is the step's name, printed in the one failure line."""

    def __init__(self, step: str, message: str):
        super().__init__(message)
        self.step = step


def pages(api, url: str, key: str, params: dict | None = None) -> list[dict]:
    """Every item of a list call, following nextPageToken until it is empty."""
    params, items = dict(params or {}), []
    while True:
        body = api.call("GET", url, params=params)
        items.extend(body.get(key, []))
        token = body.get("nextPageToken")
        if not token:
            return items
        params["pageToken"] = token


def wait_operation(api, operation: dict, step: str, sleep=time.sleep) -> dict:
    deadline = time.monotonic() + OPERATION_TIMEOUT_SECONDS
    while not operation.get("done"):
        if time.monotonic() > deadline:
            raise DeployError(step, f"operation {operation.get('name')} not done after {OPERATION_TIMEOUT_SECONDS} s")
        sleep(POLL_SECONDS)
        operation = api.call("GET", f"{RUN_API}/{operation['name']}")
    if "error" in operation:
        raise DeployError(step, f"the revision failed: {operation['error'].get('message', operation['error'])}")
    return operation.get("response", {})


# ---- naming (the one place)


def revision_name(service: str, version_id: str, commit: str, stamp: int) -> str:
    """The name deploy.py gives the revision it creates. Cloud Run needs it to start with the service name and
    be unique per service, so the stamp (seconds) makes a repeated deploy of the same version a new revision.
    It is chosen before the PATCH so the same PATCH can give it a traffic target of 0 percent."""
    return f"{service}-v{version_id}-{commit[:7]}-{stamp}"


def short_name(name: str) -> str:
    """A revision's name without its path: the API's traffic fields take the short one."""
    return name.rsplit("/", 1)[-1]


def to_revision(revision: str, percent: int, tag: str | None = None) -> dict:
    """One traffic target: `percent` of the traffic to a named revision, with an optional tag."""
    target = {"type": TARGET_REVISION, "revision": short_name(revision), "percent": percent}
    if tag:
        target["tag"] = tag
    return target


@dataclass(frozen=True)
class Candidate:
    revision: str
    url: str  # the tagged URL; not the service URL


class CloudRun:
    """Services and revisions of one project and region, through deploy.Api (`step` names it in an error)."""

    def __init__(self, api, project: str, region: str, sleep=time.sleep):
        self.api, self.project, self.region, self.sleep = api, project, region, sleep

    def path(self, service: str) -> str:
        return f"{RUN_API}/projects/{self.project}/locations/{self.region}/services/{service}"

    def get(self, service: str) -> dict:
        return self.api.call("GET", self.path(service))

    def revision(self, service: str, revision: str) -> dict:
        return self.api.call("GET", f"{self.path(service)}/revisions/{short_name(revision)}")

    def revisions(self, service: str) -> list[dict]:
        return pages(self.api, f"{self.path(service)}/revisions", "revisions")

    def patch(self, service: str, body: dict, mask: str, step: str) -> None:
        """One PATCH, waited for. The mask names every field the body sets: a repeated field in it is replaced
        whole, so a list must be sent complete."""
        operation = self.api.call("PATCH", self.path(service), params={"updateMask": mask}, json=body)
        wait_operation(self.api, operation, step, self.sleep)

    def set_traffic(self, service: str, targets: list[dict], step: str) -> None:
        self.patch(service, {"traffic": targets}, "traffic", step)

    # ---- what a service document says (trafficStatuses is what is, `traffic` is what was asked)

    @staticmethod
    def serving_revision(document: dict, service: str) -> str:
        """The revision holding 100 percent of the traffic. A split, or no revision at all, is an error:
        every rollout step assumes one serving revision."""
        held = [short_name(s.get("revision", "")) for s in document.get("trafficStatuses") or []
                if s.get("percent") == 100 and s.get("revision")]
        if len(held) != 1:
            raise DeployError("traffic", f"{service} has no single revision holding 100 percent of its traffic "
                                         f"(trafficStatuses: {document.get('trafficStatuses')})")
        return held[0]

    @staticmethod
    def candidate(document: dict) -> Candidate | None:
        """The revision carrying TAG and its tagged URL, or None when no revision does."""
        for status in document.get("trafficStatuses") or []:
            if status.get("tag") == TAG and status.get("revision"):
                return Candidate(short_name(status["revision"]), status.get("uri", ""))
        return None
