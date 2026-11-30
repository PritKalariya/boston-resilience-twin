"""Checks on .github/workflows/monitor.yml and the dispatch inputs it sends to model.yml (#163).

ci-writer can be used on main only (ADR-030), so the monitor workflow cannot run on a pull request; these tests
hold its shape until it runs on main. Each check is a function that returns the problems it finds, and the
mutation tests prove a check fails on the mistake it is for.
"""

from __future__ import annotations

import copy
import re

import pytest
import yaml
from conftest import WORKFLOWS

from monitoring import dispatch

MONITOR = WORKFLOWS / "monitor.yml"
MODEL = WORKFLOWS / "model.yml"
WRITER = "ci-writer@boston-resilience-twin-p2.iam.gserviceaccount.com"


def triggers(workflow: dict) -> dict:
    return workflow.get("on") or workflow.get(True) or {}  # YAML 1.1 reads a bare `on` as True


@pytest.fixture(scope="module")
def text() -> str:
    return MONITOR.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def monitor(text) -> dict:
    return yaml.safe_load(text)


@pytest.fixture(scope="module")
def model() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def job(workflow: dict) -> dict:
    (only,) = workflow["jobs"].values()
    return only


def steps(workflow: dict) -> list[dict]:
    return job(workflow)["steps"]


def step(workflow: dict, step_id: str) -> dict:
    return next(s for s in steps(workflow) if s.get("id") == step_id)


# --- Checks ----------------------------------------------------------------------------------------------------


def check_triggers(workflow: dict) -> list[str]:
    problems = []
    on = triggers(workflow)
    if set(on) != {"schedule", "workflow_dispatch"}:
        problems.append(f"triggers are {sorted(map(str, on))}, not schedule and workflow_dispatch")
    if [s.get("cron") for s in on.get("schedule") or []] != ["30 1 * * *"]:
        problems.append("the schedule is not 01:30 UTC daily (20:30 Boston, after the evening run)")
    inputs = (on.get("workflow_dispatch") or {}).get("inputs") or {}
    if inputs.get("retrain_reason", {}).get("type") != "string" or inputs.get("dry_run", {}).get("type") != "boolean":
        problems.append("workflow_dispatch lacks the retrain_reason (string) and dry_run (boolean) inputs")
    return problems


def check_main_only(workflow: dict) -> list[str]:
    return [f"job {name} does not run on refs/heads/main only" for name, j in workflow["jobs"].items()
            if str(j.get("if", "")).replace(" ", "") != "github.ref=='refs/heads/main'"]


def check_permissions(workflow: dict) -> list[str]:
    problems = []
    if workflow.get("permissions") != {"contents": "read"}:
        problems.append("the workflow's default permissions are not contents: read only")
    for name, j in workflow["jobs"].items():
        if j.get("permissions") != {"contents": "read", "id-token": "write", "actions": "write"}:
            problems.append(f"job {name} permissions are not contents read, id-token and actions write")
    return problems


def check_auth(workflow: dict, model: dict) -> list[str]:
    """Authenticates exactly as model.yml's main-only step: the same action, provider and ci-writer."""
    model_auth = next(s for s in model["jobs"]["pipeline"]["steps"] if s.get("id") == "auth_writer")
    ours = [s for s in steps(workflow) if str(s.get("uses", "")).startswith("google-github-actions/auth@")]
    if len(ours) != 1:
        return [f"{len(ours)} Google auth steps, not one"]
    problems = []
    if ours[0]["uses"] != model_auth["uses"]:
        problems.append("the auth action is not model.yml's pinned version")
    with_ = ours[0].get("with") or {}
    if with_.get("workload_identity_provider") != model_auth["with"]["workload_identity_provider"]:
        problems.append("the Workload Identity provider is not model.yml's")
    if with_.get("service_account") != WRITER:
        problems.append("the service account is not ci-writer")
    return problems


def check_no_splicing(text: str) -> list[str]:
    """An input or step output reaches a script only through an env line, never as text of the script."""
    problems = []
    for number, line in enumerate(text.splitlines(), 1):
        if "${{" in line and ("inputs." in line or "steps." in line or "secrets." in line):
            if not re.match(r"^\s+[A-Z_]+: \$\{\{ [^}]+ \}\}\s*$", line):
                problems.append(f"line {number} puts an expression outside an env line: {line.strip()}")
    return problems


def check_order(workflow: dict) -> list[str]:
    ids = [s.get("id") for s in steps(workflow)]
    wanted = ["auth", "build", "download", "grade", "drift", "decide", "decisions", "runs", "plan", "dispatch"]
    present = [i for i in ids if i in wanted]
    problems = [] if present == wanted else [f"steps run in the order {present}, not {wanted}"]
    if steps(workflow)[-1].get("name") != "Notify Slack" or steps(workflow)[-1].get("if") != "always()":
        problems.append("Notify Slack is not the last step, run always")
    return problems


# --- The workflow as it is -------------------------------------------------------------------------------------


def test_it_runs_daily_after_the_evening_run_and_by_hand(monitor):
    assert check_triggers(monitor) == []


def test_it_runs_on_main_only(monitor):
    assert check_main_only(monitor) == []


def test_its_permissions_are_the_least_it_needs(monitor):
    assert check_permissions(monitor) == []


def test_it_authenticates_like_model_yml(monitor, model):
    assert check_auth(monitor, model) == []


def test_no_input_or_output_is_spliced_into_a_script(text):
    assert check_no_splicing(text) == []


def test_the_steps_run_in_order(monitor):
    assert check_order(monitor) == []


def test_one_monitor_at_a_time_and_none_cancelled(monitor):
    assert monitor["concurrency"] == {"group": "monitor", "cancel-in-progress": False}


def test_the_stubs_and_the_plan_run_in_the_image_with_no_network(monitor):
    for step_id, module in [("grade", "monitoring.stubs grade"), ("drift", "monitoring.stubs drift"),
                            ("decide", "monitoring.stubs decide"), ("plan", "monitoring.dispatch")]:
        script = step(monitor, step_id)["run"]
        assert "docker run --rm --network none" in script and f"python -m {module}" in script, step_id
        assert '-v "$PWD/bucket:/data:ro"' in script, f"{step_id} must read the bucket copy read-only"


def test_it_reads_the_latest_decision_from_the_bucket(monitor):
    assert '"$BUCKET/monitoring/decisions/*.json"' in step(monitor, "decisions")["run"]
    assert job(monitor)["env"]["BUCKET"] == "gs://boston-resilience-twin-data"


def test_the_dispatch_sends_reason_and_manifest_and_skips_a_dry_run(monitor):
    dispatch_step = step(monitor, "dispatch")
    assert dispatch_step["if"] == "env.DRY_RUN != 'true'"
    assert 'gh workflow run model.yml --repo "$GITHUB_REPOSITORY" --ref main -f reason="$reason" -f manifest="$manifest"' \
        in dispatch_step["run"]


def test_slack_hears_about_every_step_that_can_fail(monitor):
    notify_step = steps(monitor)[-1]
    with_ids = [s["id"] for s in steps(monitor) if s.get("id")]
    assert sorted(k.removeprefix("OUTCOME_").lower() for k in notify_step["env"] if k.startswith("OUTCOME_")) \
        == sorted(with_ids)
    assert "python3 -m monitoring.notify" in notify_step["run"]


# --- model.yml's side of the dispatch -----------------------------------------------------------------------------


def test_model_yml_accepts_reason_and_manifest(model):
    inputs = triggers(model)["workflow_dispatch"]["inputs"]
    assert {name: spec["type"] for name, spec in inputs.items()} == {"reason": "string", "manifest": "string"}
    assert all(spec["required"] is False and spec["default"] == "" for spec in inputs.values())


def test_model_yml_names_a_dispatched_run_as_the_plan_expects(model):
    assert model["run-name"] == "${{ inputs.reason && format('Model: retrain, {0}', inputs.reason) || '' }}"
    assert dispatch.TITLE_PREFIX == "Model: retrain, "
    assert dispatch.DECISION_TITLE.match("Model: retrain, decision 2026-12-03: fairness_gap")


def test_model_yml_records_the_reason_in_its_summary_and_artifacts(model):
    pipeline = model["jobs"]["pipeline"]["steps"]
    record = next(s for s in pipeline if s.get("id") == "record")
    assert pipeline.index(record) == 1, "recorded first after the checkout, before anything can fail"
    assert record["if"] == "github.event_name == 'workflow_dispatch'"
    assert record["env"]["REASON"] == "${{ inputs.reason }}" and record["env"]["MANIFEST"] == "${{ inputs.manifest }}"
    assert "> artifacts/dispatch.json" in record["run"] and '>> "$GITHUB_STEP_SUMMARY"' in record["run"]
    upload = next(s for s in pipeline if s.get("name") == "Upload artifacts")
    assert upload["with"]["path"] == "artifacts/"


def test_model_yml_does_not_splice_its_inputs():
    lines = [line for line in MODEL.read_text(encoding="utf-8").splitlines() if "inputs." in line and "${{" in line]
    assert lines and all(re.match(r"^\s+[A-Z_]+: \$\{\{ inputs\.\w+ \}\}$", line) or line.startswith("run-name:")
                         for line in lines)


# --- Each check catches its mistake ------------------------------------------------------------------------------


def mutated(workflow: dict, change) -> dict:
    copied = copy.deepcopy(workflow)
    change(copied)
    return copied


def test_the_checks_catch_their_mistakes(monitor, model, text):
    on = "on" if "on" in monitor else True
    assert check_triggers(mutated(monitor, lambda w: w[on]["schedule"][0].update(cron="0 12 * * *")))
    assert check_triggers(mutated(monitor, lambda w: w[on].update(push={"branches": ["main"]})))
    assert check_triggers(mutated(monitor, lambda w: w[on]["workflow_dispatch"]["inputs"].pop("dry_run")))
    assert check_main_only(mutated(monitor, lambda w: job(w).pop("if")))
    assert check_permissions(mutated(monitor, lambda w: job(w)["permissions"].update(contents="write")))
    assert check_permissions(mutated(monitor, lambda w: w.update(permissions="write-all")))
    assert check_auth(mutated(monitor, lambda w: steps(w)[1]["with"].update(
        service_account="ci-reader@boston-resilience-twin-p2.iam.gserviceaccount.com")), model)
    assert check_auth(mutated(monitor, lambda w: steps(w)[1].update(uses="google-github-actions/auth@v3")), model)
    assert check_auth(mutated(monitor, lambda w: steps(w).pop(1)), model)
    assert check_no_splicing(text.replace('--reason "$RETRAIN_REASON"', '--reason "${{ inputs.retrain_reason }}"'))
    assert check_order(mutated(monitor, lambda w: steps(w).insert(3, steps(w).pop(8))))
    assert check_order(mutated(monitor, lambda w: steps(w).append({"name": "after", "run": "true"})))
