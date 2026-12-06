"""Checks on .github/workflows/monitor.yml and the dispatch inputs it sends to model.yml (#163, #169).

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


DATA_STEPS = ["build", "download", "history", "inputs", "fetch", "grade", "drift", "output", "upload", "decide", "decisions",
              "metrics", "publish", "runs", "plan", "dispatch"]
NEEDS_GOOGLE = ("download", "history", "fetch", "upload", "decisions", "publish")  # the steps that call gcloud


def check_order(workflow: dict) -> list[str]:
    """The data steps in order; the build before the auth, which writes credentials into the build context;
    the auth before every step that calls Google Cloud."""
    ids = [s.get("id") for s in steps(workflow)]
    present = [i for i in ids if i in DATA_STEPS]
    problems = [] if present == DATA_STEPS else [f"steps run in the order {present}, not {DATA_STEPS}"]
    if "auth" not in ids:
        return problems + ["no auth step"]
    auth = ids.index("auth")
    if "build" in ids and ids.index("build") > auth:
        problems.append("the image is built after the auth step, with its credentials file in the build context")
    late = [i for i in NEEDS_GOOGLE if i in ids and ids.index(i) < auth]
    if late:
        problems.append(f"{late} run before the auth step")
    if steps(workflow)[-1].get("name") != "Notify Slack" or steps(workflow)[-1].get("if") != "always()":
        problems.append("Notify Slack is not the last step, run always")
    return problems


def check_dry_run_writes_nothing(workflow: dict) -> list[str]:
    """A dry run writes nothing to the bucket or Cloud Monitoring and dispatches nothing (ADR-045 decision 9)."""
    return [f"step {i} runs on a dry run" for i in ("upload", "publish", "dispatch")
            if "env.DRY_RUN != 'true'" not in str(step(workflow, i).get("if", ""))]


FRESHNESS_AFTER_A_FAILURE = {
    "metrics": "always() && steps.download.outcome == 'success'",
    "publish": "always() && env.DRY_RUN != 'true' && steps.metrics.outcome == 'success'",
}


def check_freshness_after_a_failure(workflow: dict) -> list[str]:
    """A failed step after the downloads still writes forecast_freshness_hours (ADR-045 decision 7): the metric
    steps run always() once the forecasts are downloaded, and the build passes --freshness-only when the job
    has failed so far."""
    problems = [f"step {i} has if {step(workflow, i).get('if')!r}, not {want!r}"
                for i, want in FRESHNESS_AFTER_A_FAILURE.items() if step(workflow, i).get("if") != want]
    build = step(workflow, "metrics")
    if (build.get("env") or {}).get("JOB_STATUS") != "${{ job.status }}":
        problems.append("the metric build does not read the job status")
    if "set -- --freshness-only" not in build["run"] or '"$@"' not in build["run"]:
        problems.append("the metric build does not pass --freshness-only after a failure")
    return problems


def check_writes_stay_under_monitoring(workflow: dict) -> list[str]:
    """Every upload goes under $BUCKET/monitoring/, the prefix ci-writer may write (iam.tf)."""
    problems = []
    for s in steps(workflow):
        for line in str(s.get("run", "")).splitlines():
            if "gcloud storage cp" not in line:
                continue
            targets = line.split("gcloud storage cp", 1)[1].split(";")[0].split()[1:]  # after the source
            for target in targets:
                if target.startswith('"$BUCKET') and not target.startswith('"$BUCKET/monitoring/'):
                    problems.append(f"step {s.get('id')} uploads outside monitoring/: {line.strip()}")
    return problems


def check_today_is_boston(workflow: dict) -> list[str]:
    """`today` is Boston's date: a UTC date would read every evening decision as stale, and the workflow
    would go quiet with no alert."""
    wanted = 'echo "today=$(TZ=America/New_York date +%F)" >> "$GITHUB_ENV"'
    lines = [line.strip() for line in step(workflow, "build")["run"].splitlines() if "today=" in line]
    return [] if lines == [wanted] else [f"today is set by {lines}, not {wanted!r}"]


def check_runs_list(workflow: dict) -> list[str]:
    """model.yml's runs on main only, with the conclusion the dispatch rule skips cancelled runs by."""
    script = step(workflow, "runs")["run"]
    problems = []
    if "--branch main" not in script:
        problems.append("the runs list is not limited to main")
    fields = re.search(r"--json (\S+)", script)
    if not fields or not {"status", "conclusion", "displayTitle", "event"} <= set(fields.group(1).split(",")):
        problems.append("the runs list lacks status, conclusion, displayTitle or event")
    return problems


def check_notify_wiring(workflow: dict) -> list[str]:
    """Slack hears that a retrain was dispatched even when the run's link was not found: the Notify step
    reads the dispatch step's `dispatched` output and passes --dispatched when it is true."""
    notify_step = steps(workflow)[-1]
    problems = []
    if (notify_step.get("env") or {}).get("DISPATCHED") != "${{ steps.dispatch.outputs.dispatched }}":
        problems.append("the Notify step does not read the dispatch step's dispatched output as DISPATCHED")
    if 'if [ "$DISPATCHED" = "true" ]; then args+=(--dispatched); fi' not in notify_step.get("run", ""):
        problems.append("the Notify step does not pass --dispatched when DISPATCHED is true")
    if '"${args[@]}"' not in notify_step.get("run", ""):
        problems.append("the Notify step does not pass its args to monitoring.notify")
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


def test_one_monitor_at_a_time_per_ref_and_none_cancelled(monitor):
    assert monitor["concurrency"] == {"group": "monitor-${{ github.ref }}", "cancel-in-progress": False}


def test_today_is_the_boston_date(monitor):
    assert check_today_is_boston(monitor) == []


def test_it_lists_model_runs_on_main_with_their_conclusion(monitor):
    assert check_runs_list(monitor) == []


IMAGE_STEPS = [("inputs", "monitoring.inputs"), ("grade", "monitoring.grade"), ("drift", "monitoring.drift"),
               ("output", "monitoring.output"), ("decide", "retraining.decide"),
               ("metrics", "monitoring.metrics"), ("plan", "monitoring.dispatch")]


@pytest.mark.parametrize(("step_id", "module"), IMAGE_STEPS)
def test_the_monitoring_code_runs_in_the_image_with_no_network(monitor, step_id, module):
    script = step(monitor, step_id)["run"]
    assert "docker run --rm --network none" in script and f"python -m {module}" in script
    assert '--user "$(id -u):$(id -g)"' in script, "must run as the user who owns the copy"
    if step_id != "output":  # output reads only grade.json and drift.json from out/
        assert '-v "$PWD/bucket:/data:ro"' in script, "must read the bucket copy read-only"
    assert "gcloud" not in script and "GOOGLE" not in script


def test_drift_reads_the_served_model_read_only(monitor):
    assert '-v "$PWD/model:/model:ro"' in step(monitor, "drift")["run"]
    assert "--model /model" in step(monitor, "drift")["run"]


def test_the_model_comes_from_deploy_py_dry_run(monitor):
    fetch = step(monitor, "fetch")["run"]
    assert 'python Serving/scripts/deploy.py --dry-run --version "$version" --keep model' in fetch
    deploy = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text(encoding="utf-8"))
    deploy_steps = [s for j in deploy["jobs"].values() for s in j["steps"]]
    setup = next(s["uses"] for s in deploy_steps if str(s.get("uses", "")).startswith("actions/setup-python@"))
    assert step(monitor, "python")["uses"] == setup, "the same pinned setup-python as deploy.yml"
    assert step(monitor, "install")["run"] == \
        "pip install -r Serving/requirements-deploy.txt -c Model-Development/requirements.lock"


def test_a_dry_run_writes_nothing(monitor):
    assert check_dry_run_writes_nothing(monitor) == []


def test_a_failed_step_still_writes_the_freshness_point(monitor):
    assert check_freshness_after_a_failure(monitor) == []


def test_uploads_stay_under_monitoring(monitor):
    assert check_writes_stay_under_monitoring(monitor) == []


def test_the_metrics_go_to_project_1(monitor):
    assert job(monitor)["env"]["PROJECT_1"] == "boston-resilience-twin"
    assert '"https://monitoring.googleapis.com/v3/projects/$PROJECT_1/timeSeries"' in step(monitor, "publish")["run"]


def test_it_reads_the_latest_decision_from_the_bucket(monitor):
    assert '"$BUCKET/monitoring/decisions/*.json"' in step(monitor, "decisions")["run"]
    assert job(monitor)["env"]["BUCKET"] == "gs://boston-resilience-twin-data"


def test_the_dispatch_sends_reason_and_manifest_and_skips_a_dry_run(monitor):
    dispatch_step = step(monitor, "dispatch")
    assert dispatch_step["if"] == "env.DRY_RUN != 'true'"
    assert 'gh workflow run model.yml --repo "$GITHUB_REPOSITORY" --ref main -f reason="$reason" -f manifest="$manifest"' \
        in dispatch_step["run"]


def test_slack_hears_that_a_retrain_was_dispatched(monitor):
    assert check_notify_wiring(monitor) == []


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
    # The reason model.yml documents is the one the plan sends, so a hand dispatch copied from it is seen as
    # this decision's dispatch: with a comma it would not match DECISION_TITLE and retrain a second time.
    description = triggers(model)["workflow_dispatch"]["inputs"]["reason"]["description"]
    assert '"decision 2026-12-03: fairness_gap"' in description
    example = re.search(r'"(decision [^"]+)"', description).group(1)
    assert dispatch.DECISION_TITLE.match(dispatch.TITLE_PREFIX + example)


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


def auth_index(workflow: dict) -> int:
    return next(n for n, s in enumerate(steps(workflow)) if s.get("id") == "auth")


def index_of(workflow: dict, step_id: str) -> int:
    return next(n for n, s in enumerate(steps(workflow)) if s.get("id") == step_id)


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
    assert check_auth(mutated(monitor, lambda w: steps(w)[auth_index(w)]["with"].update(
        service_account="ci-reader@boston-resilience-twin-p2.iam.gserviceaccount.com")), model)
    assert check_auth(mutated(monitor, lambda w: steps(w)[auth_index(w)].update(
        uses="google-github-actions/auth@v3")), model)
    assert check_auth(mutated(monitor, lambda w: steps(w).pop(auth_index(w))), model)
    assert check_no_splicing(text.replace('--reason "$RETRAIN_REASON"', '--reason "${{ inputs.retrain_reason }}"'))
    assert check_order(mutated(monitor, lambda w: steps(w).insert(3, steps(w).pop(8))))
    assert check_order(mutated(monitor, lambda w: steps(w).append({"name": "after", "run": "true"})))
    # the build moved back after the auth, the auth after the downloads, the auth removed
    assert check_order(mutated(monitor, lambda w: steps(w).insert(auth_index(w), steps(w).pop(auth_index(w) - 1))))
    assert check_order(mutated(monitor, lambda w: steps(w).insert(
        index_of(w, "download"), steps(w).pop(auth_index(w)))))
    assert check_order(mutated(monitor, lambda w: steps(w).pop(auth_index(w))))
    for utc in ("date +%F", "TZ=UTC date +%F", "date -u +%F"):
        assert check_today_is_boston(mutated(monitor, lambda w, utc=utc: step(w, "build").update(
            run=step(w, "build")["run"].replace("TZ=America/New_York date +%F", utc))))
    assert check_runs_list(mutated(monitor, lambda w: step(w, "runs").update(
        run=step(w, "runs")["run"].replace(" --branch main", ""))))
    assert check_runs_list(mutated(monitor, lambda w: step(w, "runs").update(
        run=step(w, "runs")["run"].replace("conclusion,", ""))))
    for step_id in ("upload", "publish", "dispatch"):
        assert check_dry_run_writes_nothing(mutated(monitor, lambda w, i=step_id: step(w, i).pop("if")))
    for step_id in ("metrics", "publish"):
        assert check_freshness_after_a_failure(mutated(monitor, lambda w, i=step_id: step(w, i).pop("if")))
    assert check_freshness_after_a_failure(mutated(monitor, lambda w: step(w, "metrics").pop("env")))
    assert check_freshness_after_a_failure(mutated(monitor, lambda w: step(w, "metrics").update(
        run=step(w, "metrics")["run"].replace(' "$@"', ""))))
    assert check_writes_stay_under_monitoring(mutated(monitor, lambda w: step(w, "upload").update(
        run=step(w, "upload")["run"].replace('"$BUCKET/monitoring/graded/"', '"$BUCKET/forecasts/"'))))
    assert check_notify_wiring(mutated(monitor, lambda w: steps(w)[-1]["env"].pop("DISPATCHED")))
    assert check_notify_wiring(mutated(monitor, lambda w: steps(w)[-1]["env"].update(
        DISPATCHED="${{ steps.dispatch.outputs.model_run_url }}")))
    assert check_notify_wiring(mutated(monitor, lambda w: steps(w)[-1].update(run="\n".join(
        line for line in steps(w)[-1]["run"].splitlines() if "--dispatched" not in line))))
