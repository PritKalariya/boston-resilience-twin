#!/usr/bin/env python3
"""Build the agent service image, deploy it to brt-agent by digest, and smoke-test it (#173, ADR-044 decision 11).

  python Agents/scripts/deploy.py [--image-digest sha256:<64 hex>]

Steps: (1) refuse a tree with uncommitted changes under what the image copies, and a HEAD that is not the tip of
origin/main, (2) docker build the runtime stage, tagged with the commit, (3) docker push and read the digest,
(4) point brt-agent at the image by digest and wait until its new revision is ready, (5) the smoke test: GET
/health, which must show the critic installed, then a dry run of POST /brief for the newest forecast in the
data bucket. A dry run calls Gemini and checks its text, but runs no critic and writes nothing (ADR-044
decision 11), so /health is where the deploy sees the critic.

The new revision serves as soon as it is ready: brt-agent's traffic is Terraform's, all of it to the latest
revision (agent.tf), so a failed smoke test leaves the new revision serving. A rollback puts an earlier image
back: --image-digest skips steps 1 to 3 and deploys that image, which must be one an earlier revision of
brt-agent ran (that revision's git-commit label is reused). Every run prints the image it deployed and the one
it replaced.

The deploy is one Cloud Run Admin API v2 PATCH of the template's containers and labels, as
Serving/scripts/deploy.py does, never gcloud: agent.tf's ignore_changes lists exactly the fields it changes.

It runs on a host with the agent's packages (Agents/requirements.txt) and the docker CLI. The smoke test reads
the forecast with the agent's own reader (agents.inputs.read_forecast). Google credentials come from
Application Default Credentials (ci-writer in .github/workflows/agent-deploy.yml). The smoke test's ID token
comes from BRT_ID_TOKEN, which the workflow mints for brt-agent's custom audience brt-agent-deploy.

Settings: Agents/deploy.csv (project, region, service, image repository and name), and the data bucket and
max_calls_per_request from Agents/config/brief.csv. No project id is in this file.

Exit codes: 0 on success, 2 on any failure, which prints one line saying which step failed.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve()
# The repository root in a checkout (Agents/scripts/deploy.py), or /app in the test image, which holds
# Agents/deploy.csv beside scripts/.
ROOT = next((p for p in (HERE.parents[2], HERE.parents[1]) if (p / "Agents" / "deploy.csv").exists()), HERE.parents[2])
DEPLOY_CSV = ROOT / "Agents" / "deploy.csv"
# Agents/config/brief.csv in a checkout, /app/config/brief.csv in the image.
BRIEF_CSV = next((p for p in (ROOT / "Agents" / "config" / "brief.csv", ROOT / "config" / "brief.csv") if p.exists()),
                 ROOT / "Agents" / "config" / "brief.csv")
# The agent's own code, for the smoke test's forecast reader. The image has it on PYTHONPATH already.
if (ROOT / "Agents" / "src").is_dir():
    sys.path.insert(0, str(ROOT / "Agents" / "src"))

from agents.bucket import Bucket, StorageError  # noqa: E402  (Agents/src, on the path above)
from agents.inputs import BadInput, MissingInput, read_forecast  # noqa: E402

# What the image is built from. An uncommitted change to any of these would put code in the image that no commit has.
CLEAN_PATHS = ("Agents", "docs/contracts/schemas", "Model-Development/requirements.lock")
SETTINGS = ("project", "region", "service", "repository", "image")
SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)
RUN_API = "https://run.googleapis.com/v2"
PATCH_MASK = "template.labels,template.containers"
COMMIT_LABEL = "git-commit"
REQUEST_TIMEOUT_SECONDS = 60
# A dry run makes up to max_calls_per_request Gemini calls inside the service's own 300 s request timeout.
BRIEF_TIMEOUT_SECONDS = 330
OPERATION_TIMEOUT_SECONDS = 600
POLL_SECONDS = 5
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
FORECAST_NAME = re.compile(r"forecasts/([0-9]{4}-[0-9]{2}-[0-9]{2})\.parquet")


class DeployError(Exception):
    """A step failed; `step` names it in the one line the run prints."""

    def __init__(self, step: str, message: str):
        super().__init__(message)
        self.step = step


# ---- settings (reviewed files, not constants)


@dataclass(frozen=True)
class Settings:
    project: str
    region: str
    service: str
    repository: str  # the Artifact Registry repository path, without the image name
    image: str
    data_bucket: str  # brief.csv's: the bucket the agent reads, so the smoke test reads the same forecast
    max_model_calls: int  # brief.csv's max_calls_per_request: the most one request may use

    @property
    def image_ref(self) -> str:
        return f"{self.repository}/{self.image}"

    @property
    def service_path(self) -> str:
        return f"{RUN_API}/projects/{self.project}/locations/{self.region}/services/{self.service}"


def read_pairs(path: Path) -> dict[str, str]:
    """A setting,value,note file as {setting: value}."""
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            return {(row.get("setting") or "").strip(): (row.get("value") or "").strip()
                    for row in csv.DictReader(stream)}
    except OSError as exc:
        raise DeployError("settings", f"cannot read {path}: {exc}") from None


def load_settings(deploy_csv: Path | None = None, brief_csv: Path | None = None) -> Settings:
    deploy_csv, brief_csv = deploy_csv or DEPLOY_CSV, brief_csv or BRIEF_CSV
    pairs = read_pairs(deploy_csv)
    missing = [name for name in SETTINGS if not pairs.get(name)]
    if missing:
        raise DeployError("settings", f"{deploy_csv.name} has no value for {', '.join(missing)}")
    brief = read_pairs(brief_csv)
    calls = brief.get("max_calls_per_request", "")
    if not brief.get("data_bucket") or not calls.isdigit() or int(calls) < 1:
        raise DeployError("settings", f"{brief_csv.name} needs data_bucket and a max_calls_per_request of 1 or more")
    return Settings(**{name: pairs[name] for name in SETTINGS}, data_bucket=brief["data_bucket"],
                    max_model_calls=int(calls))


# ---- running programs (a fake in the tests)


class Runner:
    """Runs a program. capture=False lets its output go to the terminal (a build is long)."""

    def run(self, argv: list[str], input: str | None = None, capture: bool = True,
            env: dict[str, str] | None = None) -> tuple[int, str]:
        """env, when given, is added to the process environment for this one call."""
        try:
            result = subprocess.run(argv, input=input, text=True, check=False,
                                    env=None if env is None else {**os.environ, **env},
                                    stdout=subprocess.PIPE if capture else None,
                                    stderr=subprocess.STDOUT if capture else None)
        except OSError as exc:
            return 127, f"cannot run {argv[0]}: {exc}"
        return result.returncode, result.stdout or ""


# ---- step 1: the tree (Serving/scripts/deploy.py's checks)


def git_commit(runner: Runner) -> str:
    code, out = runner.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"])
    commit = out.strip()
    if code != 0 or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise DeployError("tree", "cannot read the git commit (is this a git checkout?)")
    return commit


def dirty_paths(runner: Runner) -> list[str]:
    code, out = runner.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", *CLEAN_PATHS])
    if code != 0:
        raise DeployError("tree", "git status failed")
    return [line for line in out.splitlines() if line.strip()]


def stale_reason(runner: Runner, commit: str) -> str:
    """Why `commit` (HEAD) is not the tip of origin/main, or "" when it is. Fetches main, then compares HEAD with
    FETCH_HEAD for equality, which a shallow checkout can do."""
    advice = "deploy from an up-to-date main checkout"
    code, out = runner.run(["git", "-C", str(ROOT), "fetch", "--quiet", "origin", "main"])
    if code != 0:
        detail = next((line.strip() for line in out.splitlines() if line.strip()), "no output")
        return f"cannot fetch origin main ({detail}); {advice}"
    code, out = runner.run(["git", "-C", str(ROOT), "rev-parse", "FETCH_HEAD"])
    tip = out.strip()
    if code != 0 or not re.fullmatch(r"[0-9a-f]{40}", tip):
        return f"cannot read the tip of origin main after the fetch; {advice}"
    if tip != commit:
        return f"HEAD {commit[:12]} is not the tip of origin main {tip[:12]}; {advice}"
    return ""


# ---- Google APIs over an authorized session


def default_session(quota_project: str):
    """An authorized requests session from Application Default Credentials: ci-writer through Workload Identity
    Federation in the workflow, `gcloud auth application-default login` on a laptop. An end-user login needs a
    quota project (project 2)."""
    import warnings

    import google.auth
    from google.auth.exceptions import DefaultCredentialsError
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials as UserCredentials

    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=".*without a quota project", category=UserWarning)
            credentials, _ = google.auth.default(scopes=list(SCOPES))
    except DefaultCredentialsError as exc:
        raise DeployError("credentials", f"no Google credentials: {exc}") from None
    if isinstance(credentials, UserCredentials):
        credentials = credentials.with_quota_project(quota_project)
    return AuthorizedSession(credentials)


def access_token(session) -> str:
    """The session's current access token, refreshed when it has none."""
    credentials = session.credentials
    if not getattr(credentials, "token", None):
        from google.auth.transport.requests import Request

        credentials.refresh(Request())
    return credentials.token


def message_of(response) -> str:
    try:
        return response.json().get("error", {}).get("message", "") or response.text[:300]
    except (ValueError, AttributeError):
        return response.text[:300]


class Api:
    """JSON calls through the session. Any refusal is a DeployError for the step that made the call."""

    def __init__(self, session, step: str):
        self.session = session
        self.step = step

    def call(self, method: str, url: str, **kwargs) -> dict:
        import requests

        try:
            response = self.session.request(method, url, timeout=REQUEST_TIMEOUT_SECONDS, **kwargs)
        except requests.RequestException as exc:
            raise DeployError(self.step, f"{method} {url} did not complete: {type(exc).__name__}") from None
        if response.status_code >= 400:
            raise DeployError(self.step, f"{method} {url} failed ({response.status_code}): {message_of(response)}")
        return response.json() if response.content else {}


def pages(api: Api, url: str, key: str) -> list[dict]:
    """Every item of a list call, following nextPageToken until it is empty."""
    params, items = {}, []
    while True:
        body = api.call("GET", url, params=params)
        items.extend(body.get(key, []))
        token = body.get("nextPageToken")
        if not token:
            return items
        params["pageToken"] = token


# ---- steps 2 and 3: build and push


def build_image(runner: Runner, settings: Settings, commit: str) -> str:
    tag = f"{settings.image_ref}:{commit[:12]}"
    code, _ = runner.run(["docker", "build", "-f", str(ROOT / "Agents" / "Dockerfile"), "--target", "runtime",
                          "--platform", "linux/amd64", "--provenance=false", "-t", tag, str(ROOT)], capture=False)
    if code != 0:
        raise DeployError("build", "docker build failed")
    return tag


@contextmanager
def registry_login(runner: Runner, session, registry: str):
    """Log in to the image registry with a short-lived access token on stdin (never in argv or a log), and log out
    after. DOCKER_CONFIG is a fresh temporary folder, deleted after, so the user's ~/.docker config and credential
    helpers are never read or changed."""
    with tempfile.TemporaryDirectory(prefix="brt-docker-") as config:
        env = {"DOCKER_CONFIG": config}
        code, _ = runner.run(["docker", "login", "-u", "oauth2accesstoken", "--password-stdin", registry],
                             input=access_token(session), env=env)
        if code != 0:
            raise DeployError("push", f"docker login to {registry} failed")
        try:
            yield env
        finally:
            runner.run(["docker", "logout", registry], env=env)


def push_image(runner: Runner, session, settings: Settings, tag: str) -> str:
    """Push the image and return its reference by registry digest."""
    registry = settings.repository.split("/", 1)[0]
    with registry_login(runner, session, registry) as env:
        code, _ = runner.run(["docker", "push", tag], capture=False, env=env)
        if code != 0:
            raise DeployError("push", f"docker push {tag} failed")
        code, out = runner.run(["docker", "image", "inspect", "--format",
                                "{{range .RepoDigests}}{{println .}}{{end}}", tag], env=env)
    prefix = settings.image_ref + "@"
    digests = [line.strip().removeprefix(prefix) for line in out.splitlines() if line.strip().startswith(prefix)]
    if code != 0 or not digests or not DIGEST.fullmatch(digests[0]):
        raise DeployError("push", f"no registry digest for {tag} after the push")
    return prefix + digests[0]


# ---- a rollback's image


def rollback_commit(api: Api, settings: Settings, image: str) -> str:
    """The git-commit label of the newest revision of the service that ran `image`. A rollback puts back only an
    image this service has run, so a mistyped digest is refused instead of deployed."""
    ran = [revision for revision in pages(api, f"{settings.service_path}/revisions", "revisions")
           if any(container.get("image") == image for container in revision.get("containers") or [])]
    if not ran:
        raise DeployError("rollback", f"no revision of {settings.service} ran {image}; give a digest that an "
                                      "earlier deploy printed")
    newest = max(ran, key=lambda revision: revision.get("createTime", ""))
    return (newest.get("labels") or {}).get(COMMIT_LABEL) or "unknown"


# ---- step 4: deploy


def patch_body(service: dict, image: str, commit: str) -> dict:
    """The change to the service. A repeated field in an update mask is replaced whole, so `containers` carries the
    service's own container as the API returned it with only `image` changed, and `labels` its own template labels
    with git-commit set. Everything Terraform set (env, resources, probe, scaling, identity) is sent back as it is."""
    template = service.get("template") or {}
    containers = [dict(container) for container in template.get("containers") or []]
    if len(containers) != 1:
        raise DeployError("deploy", f"the service has {len(containers)} containers; expected 1")
    containers[0]["image"] = image
    labels = {**(template.get("labels") or {}), COMMIT_LABEL: commit[:12]}
    return {"template": {"labels": labels, "containers": containers}}


def image_of(resource: dict) -> str:
    """The image of a revision, or of a service's template."""
    containers = resource.get("containers") or (resource.get("template") or {}).get("containers") or [{}]
    return containers[0].get("image", "")


def serving_image(api: Api, service: dict) -> str:
    """The image of the revision that serves now, the latest ready one. The template's image can be newer: a
    revision that never became ready leaves its image in the template while the one before it serves."""
    ready = service.get("latestReadyRevision")
    return image_of(api.call("GET", f"{RUN_API}/{ready}")) if ready else ""


def wait_operation(api: Api, operation: dict, sleep=time.sleep, clock=time.monotonic) -> None:
    deadline = clock() + OPERATION_TIMEOUT_SECONDS
    while not operation.get("done"):
        if clock() > deadline:
            raise DeployError("deploy", f"operation {operation.get('name')} not done after "
                                        f"{OPERATION_TIMEOUT_SECONDS} s")
        sleep(POLL_SECONDS)
        operation = api.call("GET", f"{RUN_API}/{operation['name']}")
    if "error" in operation:
        raise DeployError("deploy", f"the revision failed: {operation['error'].get('message', operation['error'])}")


def deploy(api: Api, settings: Settings, image: str, commit: str, sleep=time.sleep) -> dict:
    """Point the service at `image` and wait until its new revision is ready. Returns the service URL, the new
    revision and the image it replaced."""
    service = api.call("GET", settings.service_path)
    previous = serving_image(api, service)
    operation = api.call("PATCH", settings.service_path, params={"updateMask": PATCH_MASK},
                         json=patch_body(service, image, commit))
    wait_operation(api, operation, sleep)
    after = api.call("GET", settings.service_path)
    ready, created = after.get("latestReadyRevision", ""), after.get("latestCreatedRevision", "")
    if not ready or ready != created:
        raise DeployError("deploy", f"revision {created or '(none)'} is not ready, so {ready or 'no revision'} "
                                    "still serves")
    if image_of(after) != image or not after.get("uri"):
        raise DeployError("deploy", f"the service runs {image_of(after) or 'no image'}, not {image}")
    return {"url": after["uri"], "revision": ready.rsplit("/", 1)[-1], "previous": previous}


# ---- step 5: the smoke test


def newest_forecast(bucket) -> date:
    """The date of the newest forecasts/<date>.parquet in the data bucket."""
    days = []
    for name in bucket.list("forecasts/"):
        match = FORECAST_NAME.fullmatch(name)
        if match:
            try:
                days.append(date.fromisoformat(match.group(1)))
            except ValueError:
                continue
    if not days:
        raise DeployError("smoke", f"no forecast file in {bucket.uri('forecasts/')} to run the dry run on")
    return max(days)


def call_service(http, method: str, url: str, token: str, timeout: int, **kwargs) -> dict:
    """One call to the service with the ID token. Cloud Run checks the token before the call reaches the agent."""
    import requests

    try:
        response = http.request(method, url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise DeployError("smoke", f"{method} {url} did not complete: {type(exc).__name__}") from None
    if response.status_code != 200:
        raise DeployError("smoke", f"{method} {url} answered {response.status_code}: {response.text[:300]}")
    try:
        return response.json()
    except ValueError:
        raise DeployError("smoke", f"{method} {url} answered 200 with a body that is not JSON") from None


def smoke(http, bucket, settings: Settings, url: str, token: str) -> dict:
    """GET /health, which must show the critic installed, then a dry run of the brief for the newest forecast,
    with the forecast's own data_version and model_version, as the evening run sends them."""
    health = call_service(http, "GET", f"{url}/health", token, REQUEST_TIMEOUT_SECONDS)
    if health.get("status") != "ok":
        raise DeployError("smoke", f"/health answered {json.dumps(health)}")
    if health.get("critic") is not True:  # the dry run skips the critic, so this is the one place to see it
        raise DeployError("smoke", f"/health answered {json.dumps(health)}: without the critic every brief ends "
                                   "no_critic and nothing is published")
    try:
        day = newest_forecast(bucket)
        forecast = read_forecast(bucket, day)
    except (MissingInput, BadInput, StorageError) as exc:
        raise DeployError("smoke", f"cannot read the newest forecast: {exc}") from None
    request = {"forecast_date": day.isoformat(), "data_version": forecast.data_version,
               "model_version": str(forecast.model_version), "max_model_calls": settings.max_model_calls,
               "dry_run": True}
    answer = call_service(http, "POST", f"{url}/brief", token, BRIEF_TIMEOUT_SECONDS, json=request)
    if answer.get("status") != "dry_run":
        failures = "; ".join(answer.get("failures") or []) or "no failure named"
        raise DeployError("smoke", f"the dry run for {day} answered {answer.get('status')!r} after "
                                   f"{answer.get('model_calls')} Gemini call(s): {failures}")
    return {"health": health, "forecast_date": day.isoformat(), "model_calls": answer.get("model_calls")}


# ---- the run


def requests_session():
    import requests

    return requests.Session()


def rollback_advice(settings: Settings, previous: str) -> str:
    if previous.startswith(settings.image_ref + "@"):
        digest = previous.split("@", 1)[1]
        return (f"the new revision serves; to put back the image it replaced, run the Agent deploy workflow with "
                f"image_digest {digest}")
    return f"the new revision serves; it replaced {previous or 'no image'}, which no rollback can put back"


def run(args, runner: Runner | None = None, session_factory=default_session, bucket_factory=Bucket, http=None,
        env=None, out=print, sleep=time.sleep) -> int:
    runner, env = runner or Runner(), os.environ if env is None else env
    step, previous, settings = "settings", None, None
    try:
        settings = load_settings()
        token = env.get("BRT_ID_TOKEN", "")
        if not token:
            raise DeployError("settings", "BRT_ID_TOKEN is not set: the smoke test calls the service with an ID "
                                          "token (the workflow mints one for the audience brt-agent-deploy)")
        if args.image_digest is not None and not DIGEST.fullmatch(args.image_digest):
            raise DeployError("settings", f"{args.image_digest!r} is not a digest (sha256:<64 hex>)")
        step = "credentials"
        session = session_factory(settings.project)
        api = Api(session, "deploy")
        if args.image_digest:
            step = "rollback"
            image = f"{settings.image_ref}@{args.image_digest}"
            commit = rollback_commit(Api(session, "rollback"), settings, image)
        else:
            step = "tree"
            commit = git_commit(runner)
            dirty = dirty_paths(runner)
            if dirty:
                detail = "\n".join(f"  {line}" for line in dirty)
                raise DeployError("tree", f"uncommitted changes under {', '.join(CLEAN_PATHS)}; the image must come "
                                          f"from a commit:\n{detail}")
            stale = stale_reason(runner, commit)
            if stale:
                raise DeployError("tree", stale)
            step = "build"
            tag = build_image(runner, settings, commit)
            step = "push"
            image = push_image(runner, session, settings, tag)
        step = "deploy"
        result = deploy(api, settings, image, commit, sleep)
        previous = result["previous"]
        out(f"{settings.service}: revision {result['revision']} serves {image} (commit {commit[:12]}), "
            f"in place of {previous or 'no image'}")
        step = "smoke"
        check = smoke(http or requests_session(), bucket_factory(settings.data_bucket, session), settings,
                      result["url"], token)
        out(f"smoke test: /health {json.dumps(check['health'])}; the dry run for {check['forecast_date']} passed "
            f"after {check['model_calls']} Gemini call(s)")
        return 0
    except DeployError as exc:
        print(f"deploy failed at step {exc.step}: {exc}", file=sys.stderr)
    except Exception as exc:  # any other failure still ends with one line naming the step
        print(f"deploy failed at step {step}: {type(exc).__name__}: {exc}", file=sys.stderr)
    if previous is not None:
        print(rollback_advice(settings, previous), file=sys.stderr)
    return 2


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--image-digest", metavar="sha256:<64 hex>",
                        help="deploy this earlier brt-agent image instead of building one (a rollback); it must be "
                             "an image an earlier revision ran")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(run(parse()))
