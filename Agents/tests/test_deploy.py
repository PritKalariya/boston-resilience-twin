"""The deploy script (#173, ADR-044 decision 11): build, push, deploy by digest, the dry-run smoke test, rollback.

Every outside call is a fake: git and docker (FakeRunner), the Cloud Run Admin API (FakeRun, which stands in for
the authorized session), the data bucket (conftest's FakeBucket, holding the consistent evening of 2026-11-26)
and the service's two routes (FakeAgent).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import BUCKET, DATA_VERSION, MODEL_VERSION, FakeBucket, find, fixture_files

sys.path.insert(0, str(find(Path(__file__).resolve().parent.parent / "scripts")))
import deploy  # noqa: E402  (Agents/scripts, on the path above)

COMMIT = "0123456789abcdef0123456789abcdef01234567"
SETTINGS = deploy.load_settings()
DIGEST = "sha256:" + "a" * 64
OLD_DIGEST = "sha256:" + "b" * 64
IMAGE = f"{SETTINGS.image_ref}@{DIGEST}"
OLD_IMAGE = f"{SETTINGS.image_ref}@{OLD_DIGEST}"
PLACEHOLDER = "us-docker.pkg.dev/cloudrun/container/hello"
URL = "https://brt-agent-example-ue.a.run.app"
TOKEN = "id-token-for-brt-agent-deploy"
OPERATION = "projects/brt-project-two/locations/us-east1/operations/op-1"


class FakeResponse:
    def __init__(self, status_code: int, body):
        self.status_code = status_code
        self.content = json.dumps(body).encode("utf-8")
        self.text = self.content.decode("utf-8")

    def json(self):
        return json.loads(self.content)


class FakeRunner:
    """git and docker, answered from a table. `calls` holds each argv with its stdin and environment."""

    def __init__(self, dirty: str = "", tip: str = COMMIT, inspect: str | None = None, fail: str = ""):
        self.calls: list[tuple[list[str], str | None, dict | None]] = []
        self.answers = {
            ("git", "rev-parse", "HEAD"): (0, COMMIT + "\n"),
            ("git", "status"): (0, dirty),
            ("git", "fetch"): (0, ""),
            ("git", "rev-parse", "FETCH_HEAD"): (0, tip + "\n"),
            ("docker", "build"): (0, ""),
            ("docker", "login"): (0, "Login Succeeded\n"),
            ("docker", "push"): (0, ""),
            ("docker", "image", "inspect"): (0, f"{IMAGE}\n" if inspect is None else inspect),
            ("docker", "logout"): (0, ""),
        }
        self.fail = tuple(fail.split())

    def run(self, argv, input=None, capture=True, env=None):
        self.calls.append((argv, input, env))
        words = [word for word in argv if word not in ("-C", str(deploy.ROOT))]
        for key, answer in self.answers.items():
            if tuple(words[:len(key)]) == key:
                return (1, "failed\n") if self.fail and key[:len(self.fail)] == self.fail else answer
        raise AssertionError(f"unexpected command {argv}")

    def commands(self) -> list[str]:
        return [" ".join(argv[:2]) for argv, _, _ in self.calls]


class FakeRun:
    """The Cloud Run Admin API v2 for brt-agent, in place of the authorized session. The revision that serves runs
    `image`; the template holds `template_image` when a later revision never became ready. A PATCH starts an
    operation and makes a new revision, which becomes ready unless `fails` names why not."""

    def __init__(self, image: str = OLD_IMAGE, template_image: str | None = None, earlier: tuple = (),
                 fails: str = "", not_ready: bool = False):
        self.credentials = SimpleNamespace(token="access-token")
        self.requests: list[tuple[str, str, dict]] = []
        name = f"projects/{SETTINGS.project}/locations/{SETTINGS.region}/services/{SETTINGS.service}"
        serving = {"name": f"{name}/revisions/brt-agent-00001-abc", "containers": [{"image": image}],
                   "createTime": "2026-12-06T12:00:00Z", "labels": {"git-commit": "111111111111"}}
        self.revisions = [*earlier, serving]
        self.service = {
            "name": name, "uri": URL,
            "template": {
                "labels": {"owner": "terraform"},
                "serviceAccount": "brt-agent@brt-project-two.iam.gserviceaccount.com",
                "timeout": "300s", "maxInstanceRequestConcurrency": 1, "scaling": {"maxInstanceCount": 1},
                "containers": [{"image": template_image or image,
                                "env": [{"name": "GEMINI_PROJECT", "value": "brt-project-two"}],
                                "resources": {"limits": {"cpu": "1", "memory": "512Mi"}, "cpuIdle": True},
                                "startupProbe": {"httpGet": {"path": "/health"}, "failureThreshold": 12}}],
            },
            "latestReadyRevision": serving["name"],
            "latestCreatedRevision": serving["name"],
        }
        self.fails, self.not_ready = fails, not_ready

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        if url == SETTINGS.service_path and method == "GET":
            return FakeResponse(200, self.service)
        if url == SETTINGS.service_path and method == "PATCH":
            template = kwargs["json"]["template"]
            self.service["template"] = {**self.service["template"], **template}
            revision = {"name": f"{self.service['name']}/revisions/brt-agent-00002-xyz",
                        "containers": template["containers"], "labels": template["labels"],
                        "createTime": "2026-12-06T13:00:00Z"}
            self.revisions.append(revision)
            self.service["latestCreatedRevision"] = revision["name"]
            if not (self.fails or self.not_ready):
                self.service["latestReadyRevision"] = revision["name"]
            return FakeResponse(200, {"name": OPERATION, "done": False})
        if url == f"{deploy.RUN_API}/{OPERATION}":
            operation = {"name": OPERATION, "done": True}
            if self.fails:
                operation["error"] = {"code": 9, "message": self.fails}
            return FakeResponse(200, operation)
        if url == f"{SETTINGS.service_path}/revisions":
            return FakeResponse(200, {"revisions": self.revisions})
        for revision in self.revisions:
            if url == f"{deploy.RUN_API}/{revision['name']}":
                return FakeResponse(200, revision)
        return FakeResponse(404, {"error": {"message": f"no {method} {url}"}})

    def patches(self) -> list[dict]:
        return [kwargs for method, _, kwargs in self.requests if method == "PATCH"]


class FakeAgent:
    """brt-agent's GET /health and POST /brief, in place of the requests session the smoke test uses."""

    def __init__(self, status_code: int = 200, health: dict | None = None, answer: dict | None = None):
        self.calls: list[dict] = []
        self.status_code = status_code
        self.health = health or {"status": "ok", "gemini_model": "gemini-3.8-flash", "critic": True}
        self.answer = answer or {"status": "dry_run", "forecast_date": "2026-11-26", "brief_uri": None,
                                 "text": "A text.", "failures": [], "model_calls": 1}

    def request(self, method, url, headers=None, timeout=None, json=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "timeout": timeout, "json": json})
        if url == f"{URL}/health":
            return FakeResponse(self.status_code, self.health)
        if url == f"{URL}/brief":
            return FakeResponse(self.status_code, self.answer)
        raise AssertionError(f"unexpected call {method} {url}")


def deploy_run(argv=(), runner=None, run_api=None, bucket=None, agent=None, env=None):
    runner = runner if runner is not None else FakeRunner()
    run_api = run_api if run_api is not None else FakeRun()
    bucket = bucket if bucket is not None else FakeBucket(fixture_files())
    agent = agent if agent is not None else FakeAgent()
    lines: list[str] = []

    def bucket_factory(name, session):
        assert (name, session) == (SETTINGS.data_bucket, run_api)
        return bucket

    code = deploy.run(deploy.parse(list(argv)), runner=runner, session_factory=lambda project: run_api,
                      bucket_factory=bucket_factory, http=agent,
                      env={"BRT_ID_TOKEN": TOKEN} if env is None else env, out=lines.append, sleep=lambda _: None)
    return SimpleNamespace(code=code, lines=lines, runner=runner, run_api=run_api, agent=agent)


def test_settings_come_from_deploy_csv_and_brief_csv():
    assert (SETTINGS.project, SETTINGS.region, SETTINGS.service) == ("boston-resilience-twin-p2", "us-east1",
                                                                     "brt-agent")
    assert SETTINGS.image_ref == "us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-agent"
    # The smoke test reads the bucket the agent reads and allows what one request may use.
    assert (SETTINGS.data_bucket, SETTINGS.max_model_calls) == (BUCKET, 3)


def test_a_missing_setting_is_refused(tmp_path):
    deploy_csv = tmp_path / "deploy.csv"
    deploy_csv.write_text("setting,value,note\nproject,p,\nregion,r,\nservice,,\n", encoding="utf-8")
    with pytest.raises(deploy.DeployError, match="no value for service, repository, image"):
        deploy.load_settings(deploy_csv)


def test_a_deploy_builds_pushes_patches_and_runs_the_dry_run():
    result = deploy_run()
    assert result.code == 0

    build, login = result.runner.calls[4][0], result.runner.calls[5]
    assert build[:2] == ["docker", "build"] and build[build.index("--target") + 1] == "runtime"
    assert build[build.index("-f") + 1] == str(deploy.ROOT / "Agents" / "Dockerfile")
    assert build[build.index("-t") + 1] == f"{SETTINGS.image_ref}:{COMMIT[:12]}"
    # The registry token goes on stdin, never in argv, with a temporary docker config.
    assert login[0][:2] == ["docker", "login"] and "--password-stdin" in login[0]
    assert login[1] == "access-token" and "access-token" not in login[0] and "DOCKER_CONFIG" in login[2]
    assert result.runner.commands()[-1] == "docker logout"

    [patch] = result.run_api.patches()
    assert patch["params"] == {"updateMask": "template.labels,template.containers"}
    [container] = patch["json"]["template"]["containers"]
    assert container["image"] == IMAGE
    # Terraform's container settings go back as they were: only the image changes.
    assert container["env"] == [{"name": "GEMINI_PROJECT", "value": "brt-project-two"}]
    assert container["startupProbe"]["httpGet"] == {"path": "/health"}
    assert patch["json"]["template"]["labels"] == {"owner": "terraform", "git-commit": COMMIT[:12]}

    health, brief = result.agent.calls
    assert health["url"] == f"{URL}/health" and health["headers"] == {"Authorization": f"Bearer {TOKEN}"}
    assert brief["url"] == f"{URL}/brief" and brief["headers"] == {"Authorization": f"Bearer {TOKEN}"}
    assert brief["json"] == {"forecast_date": "2026-11-26", "data_version": DATA_VERSION,
                             "model_version": MODEL_VERSION, "max_model_calls": 3, "dry_run": True}
    assert brief["timeout"] > 300  # the service's own request timeout

    assert result.lines[0] == (f"brt-agent: revision brt-agent-00002-xyz serves {IMAGE} (commit {COMMIT[:12]}), "
                               f"in place of {OLD_IMAGE}")
    assert result.lines[1].endswith("the dry run for 2026-11-26 passed after 1 Gemini call(s)")
    assert '"critic": true' in result.lines[1]


def test_the_dry_run_takes_the_newest_forecast_file():
    files = {**fixture_files(), "forecasts/2026-11-25.parquet": b"older", "forecasts/2026-11-26.brief.json": b"{}",
             "forecasts/2026-11-27.records.json": b"[]", "forecasts/2026-13-01.parquet": b"not a date",
             "forecasts/old/2026-12-01.parquet": b"deeper"}
    assert deploy.newest_forecast(FakeBucket(files)).isoformat() == "2026-11-26"


def test_no_forecast_file_fails_the_smoke_test_and_names_the_digest_to_put_back(capsys):
    result = deploy_run(bucket=FakeBucket({}))
    assert result.code == 2
    err = capsys.readouterr().err
    assert "deploy failed at step smoke: no forecast file in gs://boston-resilience-twin-data/forecasts/" in err
    assert f"run the Agent deploy workflow with image_digest {OLD_DIGEST}" in err
    assert [call["url"] for call in result.agent.calls] == [f"{URL}/health"]


def test_a_dry_run_that_does_not_pass_fails_the_deploy(capsys):
    answer = {"status": "rejected", "forecast_date": "2026-11-26", "brief_uri": None, "text": None,
              "failures": ["sentence 2 names a number that no claim holds"], "model_calls": 3}
    result = deploy_run(agent=FakeAgent(answer=answer))
    assert result.code == 2
    err = capsys.readouterr().err
    assert ("the dry run for 2026-11-26 answered 'rejected' after 3 Gemini call(s): sentence 2 names a number that "
            "no claim holds") in err


@pytest.mark.parametrize("health", [
    {"status": "ok", "gemini_model": "gemini-3.8-flash", "critic": False},
    {"status": "ok", "gemini_model": "gemini-3.8-flash"},  # an image from before the critic
    {"status": "ok", "gemini_model": "gemini-3.8-flash", "critic": "true"},
])
def test_a_revision_without_the_critic_fails_the_smoke_test_before_the_dry_run(capsys, health):
    result = deploy_run(agent=FakeAgent(health=health))
    assert result.code == 2
    err = capsys.readouterr().err
    assert (f"deploy failed at step smoke: /health answered {json.dumps(health)}: without the critic every "
            "brief ends no_critic and nothing is published") in err
    assert f"run the Agent deploy workflow with image_digest {OLD_DIGEST}" in err
    assert [call["url"] for call in result.agent.calls] == [f"{URL}/health"]


def test_a_refused_health_check_fails_the_deploy(capsys):
    result = deploy_run(agent=FakeAgent(status_code=403, health={"error": "Forbidden"}))
    assert result.code == 2
    assert f"deploy failed at step smoke: GET {URL}/health answered 403" in capsys.readouterr().err


def test_the_placeholder_image_has_nothing_to_put_back(capsys):
    result = deploy_run(run_api=FakeRun(image=PLACEHOLDER), agent=FakeAgent(health={"status": "starting"}))
    assert result.code == 2
    err = capsys.readouterr().err
    assert f"it replaced {PLACEHOLDER}, which no rollback can put back" in err


def test_uncommitted_changes_stop_the_deploy_before_the_build(capsys):
    result = deploy_run(runner=FakeRunner(dirty=" M Agents/src/agents/prompt.py\n"))
    assert result.code == 2
    assert "uncommitted changes under Agents" in capsys.readouterr().err
    assert "docker build" not in result.runner.commands() and result.run_api.requests == []


def test_a_head_that_is_not_the_tip_of_main_is_refused(capsys):
    result = deploy_run(runner=FakeRunner(tip="f" * 40))
    assert result.code == 2
    assert f"HEAD {COMMIT[:12]} is not the tip of origin main ffffffffffff" in capsys.readouterr().err
    assert "docker build" not in result.runner.commands()


def test_no_id_token_stops_the_run_before_anything_happens(capsys):
    result = deploy_run(env={})
    assert result.code == 2
    assert "deploy failed at step settings: BRT_ID_TOKEN is not set" in capsys.readouterr().err
    assert result.runner.calls == [] and result.run_api.requests == []


def test_a_failed_build_stops_before_the_push(capsys):
    result = deploy_run(runner=FakeRunner(fail="docker build"))
    assert result.code == 2
    assert "deploy failed at step build: docker build failed" in capsys.readouterr().err
    assert "docker push" not in result.runner.commands() and result.run_api.patches() == []


def test_a_push_with_no_digest_is_refused(capsys):
    result = deploy_run(runner=FakeRunner(inspect="other.example/brt-agent@sha256:" + "c" * 64 + "\n"))
    assert result.code == 2
    assert "deploy failed at step push: no registry digest" in capsys.readouterr().err
    assert result.runner.commands()[-1] == "docker logout" and result.run_api.patches() == []


def test_a_revision_that_fails_to_start_is_reported(capsys):
    result = deploy_run(run_api=FakeRun(fails="The user-provided container failed the configured startup probe"))
    assert result.code == 2
    err = capsys.readouterr().err
    assert "deploy failed at step deploy: the revision failed: The user-provided container failed" in err
    assert result.agent.calls == []


def test_a_revision_that_is_not_ready_is_reported(capsys):
    result = deploy_run(run_api=FakeRun(not_ready=True))
    assert result.code == 2
    assert "revision projects/" in capsys.readouterr().err and result.agent.calls == []


def test_a_rollback_puts_back_an_image_an_earlier_revision_ran():
    earlier = ({"name": "brt-agent-00000-old", "containers": [{"image": OLD_IMAGE}],
                "createTime": "2026-12-06T10:00:00Z", "labels": {"git-commit": "fedcba987654"}},)
    result = deploy_run(["--image-digest", OLD_DIGEST], run_api=FakeRun(image=IMAGE, earlier=earlier))
    assert result.code == 0
    assert result.runner.calls == []  # no git, no build, no push
    [patch] = result.run_api.patches()
    assert patch["json"]["template"]["containers"][0]["image"] == OLD_IMAGE
    assert patch["json"]["template"]["labels"]["git-commit"] == "fedcba987654"
    assert result.lines[0].endswith(f"serves {OLD_IMAGE} (commit fedcba987654), in place of {IMAGE}")


def test_the_image_replaced_is_the_one_serving_not_a_failed_one_in_the_template():
    broken = f"{SETTINGS.image_ref}@sha256:" + "e" * 64
    result = deploy_run(run_api=FakeRun(image=OLD_IMAGE, template_image=broken))
    assert result.code == 0
    assert result.lines[0].endswith(f"in place of {OLD_IMAGE}")


def test_a_rollback_refuses_a_digest_no_revision_ran(capsys):
    result = deploy_run(["--image-digest", "sha256:" + "d" * 64], run_api=FakeRun(image=IMAGE))
    assert result.code == 2
    assert "deploy failed at step rollback: no revision of brt-agent ran" in capsys.readouterr().err
    assert result.run_api.patches() == []


def test_a_malformed_digest_is_refused_before_anything_happens(capsys):
    result = deploy_run(["--image-digest", "sha256:abc"])
    assert result.code == 2
    assert "'sha256:abc' is not a digest" in capsys.readouterr().err
    assert result.run_api.requests == []


def test_a_service_with_two_containers_is_refused():
    service = {"template": {"containers": [{"image": "a"}, {"image": "b"}]}}
    with pytest.raises(deploy.DeployError, match="2 containers; expected 1"):
        deploy.patch_body(service, IMAGE, COMMIT)
