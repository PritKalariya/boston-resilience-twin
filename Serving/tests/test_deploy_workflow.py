"""Checks on .github/workflows/deploy.yml and the dispatch job of model.yml (#161, #166, ADR-038, ADR-042). The deploy
workflow runs only after a merge, because ci-writer can be used on main only (ADR-030), so these tests are what holds
its shape before then. The mutation tests prove each check fails on the mistake it is for."""

from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent


def find_workflow(name: str) -> Path | None:
    """A workflow file in the test image (/app/.github/workflows) or in a checkout."""
    return next((p for p in (HERE.parent / ".github" / "workflows" / name,
                             HERE.parents[1] / ".github" / "workflows" / name) if p.exists()), None)


WORKFLOW = find_workflow("deploy.yml")
MODEL = find_workflow("model.yml")
MAIN = "github.ref == 'refs/heads/main'"


def triggers(workflow: dict) -> dict:
    return workflow.get("on") or workflow.get(True) or {}  # YAML 1.1 reads a bare `on` as True


def check_triggers(workflow: dict) -> list[str]:
    on = triggers(workflow)
    problems = []
    if set(on) != {"workflow_dispatch", "push"}:
        problems.append(f"triggers are {sorted(map(str, on))}, not workflow_dispatch and push")
    push = on.get("push") or {}
    if push.get("branches") != ["main"] or sorted(push.get("paths") or []) != ["Frontend/**", "Serving/**"]:
        problems.append(f"push is {push}, not main with the paths Serving/** and Frontend/**")
    if set((on.get("workflow_dispatch") or {}).get("inputs") or {}) != {"version"}:
        problems.append("the dispatch has no `version` input")
    return problems


def check_main_guard(workflow: dict) -> list[str]:
    """Every job is guarded to main: the `deploy` job runs on it, and the `not-main` job fails anywhere else."""
    problems = []
    for name, job in workflow["jobs"].items():
        condition = str(job.get("if", "")).replace('"', "'")
        if name == "not-main":
            if condition != "github.ref != 'refs/heads/main'":
                problems.append("not-main does not run exactly when the ref is not main")
        elif condition != MAIN:
            problems.append(f"job {name} does not run on refs/heads/main only")
    return problems


def check_concurrency(workflow: dict) -> list[str]:
    group = str(workflow.get("concurrency", {}).get("group", ""))
    problems = []
    if workflow.get("concurrency", {}).get("cancel-in-progress") is not False:
        problems.append("a running deploy can be cancelled")
    if "&& 'deploy' ||" not in group and group != "deploy":
        problems.append(f"main's group is not `deploy`: {group!r}")
    return problems


def check_permissions(workflow: dict) -> list[str]:
    """contents: read at the top; each job holds contents: read, and the deploy job also id-token: write."""
    problems = []
    if workflow.get("permissions") != {"contents": "read"}:
        problems.append(f"workflow permissions are {workflow.get('permissions')}, not contents: read")
    for name, job in workflow["jobs"].items():
        wanted = {"contents": "read", "id-token": "write"} if name == "deploy" else {"contents": "read"}
        if job.get("permissions") != wanted:
            problems.append(f"{name} permissions are {job.get('permissions')}, not {wanted}")
    return problems


def check_shell_input(text: str) -> list[str]:
    return ["the input is spliced into a script"] if "${{ inputs." in text.replace("VERSION: ${{ inputs.version }}", "") else []


@pytest.fixture(scope="module")
def text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def workflow(text) -> dict:
    return yaml.safe_load(text)


@pytest.fixture(scope="module")
def steps(workflow) -> list[dict]:
    return workflow["jobs"]["deploy"]["steps"]


def step(steps, name_start: str) -> dict:
    (found,) = [s for s in steps if s.get("name", "").startswith(name_start)]
    return found


# ---- deploy.yml


def test_the_triggers_are_a_dispatch_with_a_version_and_a_push_to_main_on_the_serving_paths(workflow):
    assert check_triggers(workflow) == []
    assert "pull_request" not in str(triggers(workflow))
    assert triggers(workflow)["workflow_dispatch"]["inputs"]["version"]["default"] == ""


def test_every_job_is_guarded_to_main_and_another_ref_fails_with_a_message(workflow):
    assert check_main_guard(workflow) == []
    (only,) = workflow["jobs"]["not-main"]["steps"]
    assert "::error::" in only["run"] and "refs/heads/main" in only["run"] and "exit 1" in only["run"]


def test_two_deploys_never_overlap_and_a_refused_ref_cannot_displace_one(workflow, text):
    assert check_concurrency(workflow) == []
    assert "deploy-refused-" in text
    assert workflow["jobs"]["deploy"]["timeout-minutes"] == 40


def test_the_only_writes_are_the_id_token(workflow):
    assert check_permissions(workflow) == []


def test_it_authenticates_as_ci_writer_and_mints_the_candidate_audience_before_the_deploy(steps):
    auth = next(s for s in steps if "google-github-actions/auth" in s.get("uses", ""))
    assert auth["with"]["service_account"].startswith("ci-writer@")
    assert auth["with"]["token_format"] == "id_token" and auth["with"]["id_token_audience"] == "brt-model-rollout"
    assert auth["with"]["id_token_include_email"] is True
    names = [s.get("name", "") for s in steps]
    assert names.index(auth["name"]) < names.index("Build, push, and deploy with no traffic")


def test_the_audience_is_the_one_terraform_gives_brt_model():
    terraform = HERE.parents[1] / "Deployment" / "terraform-project2" / "cloud_run.tf"
    if not terraform.exists():
        pytest.skip("the Terraform files are not in the test image; the check runs in a checkout")
    assert 'custom_audience = "brt-model-rollout"' in terraform.read_text(encoding="utf-8")


def test_its_auth_step_is_model_ymls_ci_writer_step(steps):
    if MODEL is None:
        pytest.skip("model.yml is not in the test image; the check runs in a checkout")
    reference = next(s for job in yaml.safe_load(MODEL.read_text(encoding="utf-8"))["jobs"].values()
                     for s in job.get("steps", []) if s.get("id") == "auth_writer")
    mine = next(s for s in steps if "google-github-actions/auth" in s.get("uses", ""))
    for key in ("workload_identity_provider", "service_account"):
        assert mine["with"][key] == reference["with"][key]
    assert mine["uses"] == reference["uses"]


def test_every_action_is_pinned_to_a_commit(workflow):
    for job in workflow["jobs"].values():
        for s in job["steps"]:
            if "uses" in s:
                assert len(s["uses"].split("@", 1)[1]) == 40, s["uses"]


def test_the_input_reaches_the_shell_through_an_environment_variable(workflow, text, steps):
    assert check_shell_input(text) == []
    assert workflow["jobs"]["deploy"]["env"]["VERSION"] == "${{ inputs.version }}"
    run = step(steps, "Build, push, and deploy")["run"]
    assert '--version "$VERSION"' in run and "${{" not in run
    assert "--no-traffic --tag candidate" in run and '--keep "$RUNNER_TEMP/model"' in run


def test_it_installs_the_deploy_requirements_under_the_lock(steps):
    run = step(steps, "Install the packages")["run"]
    assert "-r Serving/requirements-deploy.txt" in run and "-c Model-Development/requirements.lock" in run


def test_the_steps_run_in_the_order_of_a_rollout(steps):
    names = [s.get("name", "") for s in steps]
    order = ["Build, push, and deploy", "Score the fixture", "Smoke test", "Move the traffic", "Abort the rollout",
             "Report the rollout", "Write the Cloud Logging entry", "Upload the smoke record"]
    positions = [next(i for i, n in enumerate(names) if n.startswith(o)) for o in order]
    assert positions == sorted(positions)
    assert "rollout.py expected" in step(steps, "Score the fixture")["run"]
    smoke = step(steps, "Smoke test")["run"]
    assert "rollout.py smoke" in smoke and "--out smoke.json" in smoke
    assert "rollout.py promote --smoke smoke.json" in step(steps, "Move the traffic")["run"]  # the record of this run's test


def test_the_smoke_step_gets_the_token_and_no_other_step_does(steps):
    holders = [s["name"] for s in steps if "BRT_ID_TOKEN" in (s.get("env") or {})]
    assert holders == ["Smoke test the candidate revisions"]
    assert steps and "id_token" in str([s for s in steps if s.get("name", "").startswith("Smoke")][0]["env"])


def test_abort_runs_on_failure_and_reporting_runs_always(steps):
    assert step(steps, "Abort the rollout")["if"].startswith("failure()")
    assert "rollout.py abort" in step(steps, "Abort the rollout")["run"]
    assert step(steps, "Report the rollout")["if"] == "always()"
    assert step(steps, "Write the Cloud Logging entry")["if"].startswith("always()")
    for gated in ("Smoke test", "Move the traffic", "Score the fixture"):
        assert "if" not in step(steps, gated)  # a failed step stops the job; nothing after it runs unasked


def test_the_log_entry_goes_to_brt_deploy_in_project_2(steps, workflow):
    run = step(steps, "Write the Cloud Logging entry")["run"]
    assert "gcloud logging write brt-deploy" in run and "--payload-type=json" in run and '--project="$PROJECT"' in run
    assert workflow["jobs"]["deploy"]["env"]["PROJECT"] == "boston-resilience-twin-p2"
    assert "::warning::" in run  # a failed write is a warning


def test_the_slack_webhook_is_exposed_to_the_report_step_only(steps):
    holders = [s["name"] for s in steps if "SLACK_ALERT_WEBHOOK" in (s.get("env") or {})]
    assert holders == ["Report the rollout"]


def test_no_training_image_credentials_and_no_data_pull_here(text):
    assert "MOUNT_GCP_CREDENTIALS" not in text and "dvc " not in text and "in_image.sh" not in text  # ADR-035 stands


def test_the_report_step_names_real_steps(steps):
    run = step(steps, "Report the rollout")["run"]
    names = [s.get("name", "") for s in steps]
    named_steps = [n for n in re.findall(r'check "([^"]+)"', run) if not n.startswith("$")]
    assert len(named_steps) == 8
    for named in named_steps:
        assert named in names, named
    assert "--outcome" in run and "--failed-check" in run and "--run-url" in run
    assert '--abort-outcome "$OUTCOME_ABORT"' in run and "OUTCOME_ABORT" in (step(steps, "Report the rollout")["env"])


def check_upload_order(steps: list[dict]) -> list[str]:
    """The upload comes after every step that writes a file it lists. A step writes a file when its script names
    it; `rollout.py report` writes log_entry.json by default, so it counts for that file too."""
    names = [s.get("name", "") for s in steps]
    upload = next((i for i, s in enumerate(steps) if "upload-artifact" in s.get("uses", "")), None)
    if upload is None:
        return ["there is no upload step"]
    listed = steps[upload]["with"]["path"].split()
    problems = []
    for wanted in ("expected.json", "smoke.json", "log_entry.json"):
        if wanted not in listed:
            problems.append(f"the upload does not list {wanted}")
    for file in listed:
        writers = [i for i, s in enumerate(steps) if file in s.get("run", "")
                   or (file == "log_entry.json" and "rollout.py report" in s.get("run", ""))]
        if not writers:
            problems.append(f"no step writes {file}")
        for i in writers:
            if i > upload:
                problems.append(f"{names[upload]} runs before {names[i]}, which writes {file}")
    return problems


def test_the_upload_comes_after_every_step_that_writes_a_file_it_lists(steps):
    assert check_upload_order(steps) == []
    assert steps[-1]["name"] == "Upload the smoke record" and steps[-1]["if"] == "always()"


def test_an_upload_before_a_writer_is_caught(steps):
    for moved_before in ("Report the rollout", "Write the Cloud Logging entry", "Smoke test"):
        bad = copy.deepcopy(steps)
        upload = bad.pop(-1)
        position = next(i for i, s in enumerate(bad) if s.get("name", "").startswith(moved_before))
        bad.insert(position, upload)
        assert check_upload_order(bad), moved_before


# ---- each check fails on the mistake it is for


def test_a_pull_request_trigger_or_a_wrong_path_is_caught(workflow):
    bad = copy.deepcopy(workflow)
    triggers(bad)["pull_request"] = {}
    assert check_triggers(bad)
    bad = copy.deepcopy(workflow)
    triggers(bad)["push"]["paths"] = ["Serving/**"]
    assert check_triggers(bad)
    bad = copy.deepcopy(workflow)
    del triggers(bad)["workflow_dispatch"]["inputs"]["version"]
    assert check_triggers(bad)


def test_a_job_without_the_main_guard_is_caught(workflow):
    bad = copy.deepcopy(workflow)
    del bad["jobs"]["deploy"]["if"]
    assert check_main_guard(bad)
    bad = copy.deepcopy(workflow)
    bad["jobs"]["not-main"]["if"] = "always()"
    assert check_main_guard(bad)


def test_a_cancelling_or_renamed_group_is_caught(workflow):
    bad = copy.deepcopy(workflow)
    bad["concurrency"]["cancel-in-progress"] = True
    assert check_concurrency(bad)
    bad = copy.deepcopy(workflow)
    bad["concurrency"]["group"] = "deploy-serving"
    assert check_concurrency(bad)


def test_another_write_permission_is_caught(workflow):
    for scope in ("packages", "actions", "contents"):
        bad = copy.deepcopy(workflow)
        bad["jobs"]["deploy"]["permissions"][scope] = "write"
        assert check_permissions(bad), scope
    bad = copy.deepcopy(workflow)
    del bad["jobs"]["deploy"]["permissions"]["id-token"]
    assert check_permissions(bad)
    bad = copy.deepcopy(workflow)
    bad["permissions"] = {"contents": "write"}
    assert check_permissions(bad)


def test_a_spliced_input_is_caught(text):
    assert check_shell_input(text + '\n      - run: echo "${{ inputs.version }}"\n')


# ---- model.yml: the dispatch job (Design 7)


@pytest.fixture(scope="module")
def model():
    if MODEL is None:
        pytest.skip("model.yml is not in the test image; the check runs in a checkout")
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def check_dispatch(model: dict) -> list[str]:
    job = model["jobs"].get("dispatch-deploy")
    if job is None:
        return ["no dispatch-deploy job"]
    problems = []
    if job.get("needs") != "pipeline":
        problems.append("it does not need the pipeline job")
    condition = str(job.get("if", ""))
    for part in ("github.ref == 'refs/heads/main'", "github.event_name != 'pull_request'", "needs.pipeline.result == 'success'"):
        if part not in condition:
            problems.append(f"its condition lacks {part}")
    if job.get("permissions") != {"contents": "read", "actions": "write"}:
        problems.append(f"its permissions are {job.get('permissions')}")
    holders = [name for name, j in model["jobs"].items() if "actions" in (j.get("permissions") or {})]
    if holders != ["dispatch-deploy"] or "actions" in (model.get("permissions") or {}):
        problems.append(f"actions: write is held by {holders} (and the workflow: {model.get('permissions')})")
    steps = job["steps"]
    read = next((s for s in steps if s.get("id") == "champion"), {})
    if "artifacts/champion.json" not in read.get("run", "") or "[ ! -f artifacts/champion.json ]" not in read.get("run", ""):
        problems.append("the version is not read from champion.json, only when it exists")
    dispatch = next((s for s in steps if s.get("id") == "dispatch"), {})
    if dispatch.get("if") != "steps.champion.outputs.version != ''":
        problems.append("the dispatch does not wait for a version from champion.json")
    if "gh workflow run deploy.yml --ref main" not in dispatch.get("run", ""):
        problems.append("it does not run deploy.yml on main")
    if "${{" in dispatch.get("run", ""):
        problems.append("the version is spliced into the script")
    notify = next((s for s in steps if s.get("name", "").startswith("Tell Slack")), {})
    if notify.get("if") != "failure()" or "rollout.py dispatch-failed" not in notify.get("run", ""):
        problems.append("a failed dispatch does not reach Slack")
    return problems


def test_the_dispatch_job_runs_after_a_champion_change_on_main_with_the_one_actions_write(model):
    assert check_dispatch(model) == []


def test_the_dispatch_job_leaves_the_rest_of_model_yml_alone(model):
    assert model["permissions"] == {"contents": "read"}
    assert model["jobs"]["pipeline"]["permissions"] == {"contents": "read", "id-token": "write"}
    assert model["jobs"]["model-ci"]["needs"] == ["changes", "pipeline"]  # the required check is what it was
    assert "dispatch-deploy" not in model["jobs"]["model-ci"]["needs"]
    assert not any("MOUNT_GCP_CREDENTIALS" in (s.get("env") or {}) for s in model["jobs"]["dispatch-deploy"]["steps"])


def test_the_dispatch_step_gets_the_webhook_only_in_the_slack_step(model):
    steps = model["jobs"]["dispatch-deploy"]["steps"]
    assert [s["name"] for s in steps if "SLACK_ALERT_WEBHOOK" in (s.get("env") or {})] == ["Tell Slack the dispatch failed"]


def test_the_dispatch_checks_catch_their_mistakes(model):
    bad = copy.deepcopy(model)
    bad["jobs"]["pipeline"]["permissions"]["actions"] = "write"
    assert check_dispatch(bad)
    bad = copy.deepcopy(model)
    bad["permissions"]["actions"] = "write"
    assert check_dispatch(bad)
    bad = copy.deepcopy(model)
    bad["jobs"]["dispatch-deploy"]["steps"][2].pop("if")
    assert check_dispatch(bad)
    bad = copy.deepcopy(model)
    bad["jobs"]["dispatch-deploy"]["if"] = "needs.pipeline.result == 'success'"
    assert check_dispatch(bad)
    bad = copy.deepcopy(model)
    bad["jobs"]["dispatch-deploy"]["steps"][1]["run"] = bad["jobs"]["dispatch-deploy"]["steps"][1]["run"].replace("[ ! -f", "[ -f")
    assert check_dispatch(bad)
    bad = copy.deepcopy(model)
    del bad["jobs"]["dispatch-deploy"]
    assert check_dispatch(bad)
