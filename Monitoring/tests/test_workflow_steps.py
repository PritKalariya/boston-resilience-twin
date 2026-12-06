"""The shell of monitor.yml's steps, run as GitHub runs it (#163): `bash --noprofile --norc -eo pipefail`.

These steps decide between a quiet day, a failure and a dispatch, so their scripts are run here, taken from
monitor.yml as they are, against a fake gcloud, gh, docker, sleep and date on PATH. Nothing reaches Google
Cloud or GitHub. The fakes:

- gcloud: logs every call to FAKE_LOG. `storage cp SRC... DEST` downloads what a gs:// SRC matches under
  FAKE_BUCKET (no match: gcloud's "matched no objects" message) or uploads local files to a gs:// DEST
  there; with FAKE_GCLOUD_DENY set every copy fails with a 403. `auth print-access-token` prints a fake token.
- curl logs its arguments and the body it would post, and exits FAKE_CURL_EXIT (0 by default).
- python (deploy.py's interpreter on the runner) logs its arguments.
- gh: logs every call to FAKE_LOG. `workflow run` exits FAKE_GH_DISPATCH_EXIT (0 by default); `run list`
  prints FAKE_GH_RUNS, or fails when FAKE_GH_LIST_FAIL is set.
- docker logs its arguments; sleep does nothing; date (the build step's only) prints its TZ and arguments.

The Notify Slack step runs the real monitoring.notify with an empty webhook, which prints the message it
would have sent.

The steps need bash and jq. The test image has both (Monitoring/Dockerfile); in a checkout without jq the
tests that need it skip, and in the image they never do.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import HERE, WORKFLOWS

import monitoring

MONITOR = WORKFLOWS / "monitor.yml"
BUCKET = "gs://boston-resilience-twin-data"
REPO = "PritKalariya/boston-resilience-twin"
SHELL = ["bash", "--noprofile", "--norc", "-eo", "pipefail"]
IN_IMAGE = WORKFLOWS == HERE.parent / ".github" / "workflows"
MODEL_URL = "https://github.com/o/r/actions/runs/77"

FAKE_GCLOUD = r"""#!/bin/bash
printf 'gcloud %s\n' "$*" >> "$FAKE_LOG"
if [ "$1 $2" = "auth print-access-token" ]; then echo "fake-token-123"; exit 0; fi
if [ -n "$FAKE_GCLOUD_DENY" ]; then
  echo "ERROR: (gcloud.storage.cp) HTTPError 403: ci-writer does not have storage.objects access" >&2; exit 1
fi
sources=("${@:3:$#-3}"); dest="${!#}"; prefix="gs://boston-resilience-twin-data/"
if [[ "$dest" == gs://* ]]; then
  rel="${dest#$prefix}"
  for f in "${sources[@]}"; do
    if [[ "$rel" == */ ]]; then target="$FAKE_BUCKET/$rel$(basename "$f")"; else target="$FAKE_BUCKET/$rel"; fi
    mkdir -p "$(dirname "$target")"; cp "$f" "$target"
  done
  exit 0
fi
src="${sources[0]}"; rel="${src#$prefix}"
matches=(); for f in $FAKE_BUCKET/$rel; do [ -e "$f" ] && matches+=("$f"); done
if [ ${#matches[@]} -eq 0 ]; then
  echo "ERROR: (gcloud.storage.cp) The following URLs matched no objects or files:" >&2; echo "$src" >&2; exit 1
fi
cp "${matches[@]}" "$dest"
"""
FAKE_GH = r"""#!/bin/bash
printf 'gh %s\n' "$*" >> "$FAKE_LOG"
if [ "$1 $2" = "workflow run" ]; then exit "${FAKE_GH_DISPATCH_EXIT:-0}"; fi
if [ "$1 $2" = "run list" ]; then
  if [ -n "$FAKE_GH_LIST_FAIL" ]; then echo "HTTP 502: Bad Gateway" >&2; exit 1; fi
  printf '%s\n' "${FAKE_GH_RUNS:-[]}"
fi
"""
FAKE_DOCKER = """#!/bin/bash
printf 'docker %s\\n' "$*" >> "$FAKE_LOG"
"""
FAKE_SLEEP = "#!/bin/bash\nexit 0\n"
FAKE_CURL = r"""#!/bin/bash
printf 'curl %s\n' "$*" >> "$FAKE_LOG"
for arg in "$@"; do if [[ "$arg" == @* ]]; then cp "${arg#@}" "$FAKE_LOG.body"; fi; done
if [ "${FAKE_CURL_EXIT:-0}" != "0" ]; then echo '{"error": {"code": 403}}'; exit "$FAKE_CURL_EXIT"; fi
echo "{}"
"""
FAKE_PYTHON = """#!/bin/bash
printf 'python %s\\n' "$*" >> "$FAKE_LOG"
"""
FAKE_DATE = '#!/bin/bash\nprintf "TZ=%s %s" "${TZ:-unset}" "$*"\n'

needs_jq = pytest.mark.skipif(shutil.which("jq") is None and not IN_IMAGE, reason="jq is not installed here")


@pytest.fixture(scope="module")
def monitor() -> dict:
    return yaml.safe_load(MONITOR.read_text(encoding="utf-8"))


def script_of(monitor: dict, step_id: str) -> str:
    (job,) = monitor["jobs"].values()
    return next(s for s in job["steps"] if s.get("id") == step_id)["run"]


class Runner:
    """One runner workspace: the fakes on PATH, a fake bucket, GITHUB_OUTPUT and GITHUB_ENV files."""

    def __init__(self, root: Path):
        self.root = root
        self.work = root / "work"
        self.bin = root / "bin"
        self.bucket = root / "fakebucket"
        self.log = root / "calls.log"
        self.output = root / "github_output"
        self.github_env = root / "github_env"
        for folder in (self.work / "bucket" / "manifests", self.work / "bucket" / "forecasts",
                       self.work / "bucket" / "monitoring" / "decisions", self.work / "model", self.work / "out",
                       self.bin, self.bucket, root / "tmp"):
            folder.mkdir(parents=True, exist_ok=True)
        for name, body in [("gcloud", FAKE_GCLOUD), ("gh", FAKE_GH), ("docker", FAKE_DOCKER), ("sleep", FAKE_SLEEP),
                           ("curl", FAKE_CURL)]:
            self.fake(name, body)
        self.log.touch()
        self.output.touch()
        self.github_env.touch()
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(root),
            "BUCKET": BUCKET,
            "PROJECT_1": "boston-resilience-twin",
            "IMAGE": "brt-monitor:ci",
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_OUTPUT": str(self.output),
            "GITHUB_ENV": str(self.github_env),
            "RUNNER_TEMP": str(root / "tmp"),
            "today": "2026-12-03",
            "FAKE_BUCKET": str(self.bucket),
            "FAKE_LOG": str(self.log),
        }

    def fake(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def put(self, relative: str, text: str = "{}") -> None:
        path = self.bucket / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def out(self, relative: str, text: str = "{}") -> Path:
        path = self.work / "out" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def plan(self, plan: dict) -> None:
        (self.work / "out" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def run(self, script: str, **env: str) -> subprocess.CompletedProcess:
        path = self.root / "step.sh"
        path.write_text(script, encoding="utf-8")
        return subprocess.run([*SHELL, str(path)], cwd=self.work, env={**self.env, **env},
                              capture_output=True, text=True, timeout=60, check=False)

    def calls(self, prefix: str) -> list[str]:
        return [line for line in self.log.read_text(encoding="utf-8").splitlines() if line.startswith(prefix)]

    def outputs(self) -> dict:
        return dict(line.split("=", 1) for line in self.output.read_text(encoding="utf-8").splitlines() if "=" in line)


@pytest.fixture
def runner(tmp_path) -> Runner:
    return Runner(tmp_path)


DISPATCH = {"dispatch": True, "forced": False, "reason": "decision 2026-12-03: fairness_gap",
            "title": "Model: retrain, decision 2026-12-03: fairness_gap",
            "manifest": f"{BUCKET}/manifests/2026-12-02.json", "why": "the decision says retrain"}
FOUND = json.dumps([{"displayTitle": DISPATCH["title"], "url": MODEL_URL, "createdAt": "2999-01-01T00:00:00Z"}])


# --- Build: the Boston date ---------------------------------------------------------------------------------


def test_the_build_step_sets_today_from_the_boston_clock(monitor, runner):
    runner.fake("date", FAKE_DATE)
    result = runner.run(script_of(monitor, "build"))
    assert result.returncode == 0, result.stderr
    assert runner.github_env.read_text(encoding="utf-8").splitlines() == ["today=TZ=America/New_York +%F"]
    assert runner.calls("docker build")


# --- Downloads: a missing file is fine, any other gcloud error fails ----------------------------------------


def test_the_first_evenings_have_nothing_to_download(monitor, runner):
    result = runner.run(script_of(monitor, "download"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"not in the bucket yet: {BUCKET}/manifests/*.json",
                                          f"not in the bucket yet: {BUCKET}/forecasts/*.parquet"]


def test_every_manifest_and_forecast_is_downloaded(monitor, runner):
    runner.put("manifests/latest.json", '{"as_of": "2026-12-02"}')
    runner.put("manifests/2026-12-02.json", '{"as_of": "2026-12-02"}')
    runner.put("forecasts/2026-12-03.parquet", "rows")
    runner.put("monitoring/2026-12-02.json")  # not read by the download
    assert runner.run(script_of(monitor, "download")).returncode == 0
    assert (runner.work / "bucket/manifests/latest.json").read_text() == '{"as_of": "2026-12-02"}'
    assert sorted(p.name for p in (runner.work / "bucket/manifests").iterdir()) == ["2026-12-02.json", "latest.json"]
    assert [p.name for p in (runner.work / "bucket/forecasts").iterdir()] == ["2026-12-03.parquet"]
    assert not (runner.work / "bucket/monitoring/2026-12-02.json").exists()


@pytest.mark.parametrize("step_id", ["download", "history", "decisions"])
def test_a_gcloud_error_that_is_not_a_missing_file_fails(monitor, runner, step_id):
    result = runner.run(script_of(monitor, step_id), FAKE_GCLOUD_DENY="1")
    assert result.returncode == 1
    assert "HTTPError 403" in result.stdout


# --- Fetch: the DVC files to their paths, and the served model through deploy.py's dry run -------------------


@needs_jq
def test_the_earlier_monitoring_outputs_are_downloaded_without_the_subfolders(monitor, runner):
    runner.put("monitoring/2026-12-01.json")
    runner.put("monitoring/2026-12-02.json")
    runner.put("monitoring/decisions/latest.json")
    assert runner.run(script_of(monitor, "history")).returncode == 0
    assert sorted(p.name for p in (runner.work / "bucket/monitoring").glob("*.json")) == [
        "2026-12-01.json", "2026-12-02.json"]
    assert not (runner.work / "bucket/monitoring/decisions/latest.json").exists()


def test_no_earlier_monitoring_output_is_fine(monitor, runner):
    result = runner.run(script_of(monitor, "history"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "no monitoring output in the bucket yet"


def test_the_fetch_puts_each_file_at_its_path_and_downloads_the_model(monitor, runner):
    runner.fake("python", FAKE_PYTHON)
    files = [{"uri": f"{BUCKET}/dvc/files/md5/ab/{'c' * 30}", "path": f"dvc/files/md5/ab/{'c' * 30}"},
             {"uri": f"{BUCKET}/dvc/files/md5/de/{'f' * 30}", "path": f"dvc/files/md5/de/{'f' * 30}"}]
    for entry in files:
        runner.put(entry["path"], entry["path"])
    runner.out("inputs.json", json.dumps({"files": files, "model_version": "3", "model_run_id": "r", "why": "w"}))
    result = runner.run(script_of(monitor, "fetch"))
    assert result.returncode == 0, result.stderr
    for entry in files:
        assert (runner.work / "bucket" / entry["path"]).read_text() == entry["path"]
    assert runner.calls("python") == ["python Serving/scripts/deploy.py --dry-run --version 3 --keep model"]


@needs_jq
def test_no_forecast_yet_fetches_no_model(monitor, runner):
    runner.fake("python", FAKE_PYTHON)
    runner.out("inputs.json", json.dumps({"files": [], "model_version": None, "model_run_id": None, "why": "w"}))
    result = runner.run(script_of(monitor, "fetch"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "no forecast yet, so no model to download"
    assert runner.calls("python") == [] and runner.calls("gcloud") == []


@needs_jq
def test_a_file_that_cannot_be_fetched_fails(monitor, runner):
    runner.fake("python", FAKE_PYTHON)
    missing = {"uri": f"{BUCKET}/dvc/files/md5/ab/{'0' * 30}", "path": f"dvc/files/md5/ab/{'0' * 30}"}
    runner.out("inputs.json", json.dumps({"files": [missing], "model_version": "3", "model_run_id": "r", "why": "w"}))
    assert runner.run(script_of(monitor, "fetch")).returncode == 1
    assert runner.calls("python") == []


# --- The monitoring output, its upload and the metric write ---------------------------------------------------


def test_the_output_is_put_in_the_bucket_copy_for_decide(monitor, runner):
    runner.out("monitoring/2026-12-03.json", '{"date": "2026-12-03"}')
    assert runner.run(script_of(monitor, "output")).returncode == 0
    assert (runner.work / "bucket/monitoring/2026-12-03.json").read_text() == '{"date": "2026-12-03"}'
    assert "python -m monitoring.output --today 2026-12-03 --work /out" in runner.calls("docker run")[0]


def test_no_output_puts_nothing_in_the_copy(monitor, runner):
    assert runner.run(script_of(monitor, "output")).returncode == 0
    assert not (runner.work / "bucket/monitoring/2026-12-03.json").exists()


def test_the_upload_writes_under_monitoring_only(monitor, runner):
    runner.out("monitoring/2026-12-03.json", '{"date": "2026-12-03"}')
    runner.out("graded/2026-11-30.parquet", "a")
    runner.out("graded/2026-12-01.parquet", "b")
    runner.out("drift.html", "<html>")
    result = runner.run(script_of(monitor, "upload"))
    assert result.returncode == 0, result.stderr
    written = sorted(p.relative_to(runner.bucket).as_posix() for p in runner.bucket.rglob("*") if p.is_file())
    assert written == ["monitoring/2026-12-03.json", "monitoring/drift/2026-12-03.html",
                       "monitoring/graded/2026-11-30.parquet", "monitoring/graded/2026-12-01.parquet"]
    assert all(f"{BUCKET}/monitoring/" in call for call in runner.calls("gcloud storage cp"))


def test_no_output_uploads_nothing(monitor, runner):
    result = runner.run(script_of(monitor, "upload"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "no monitoring output to upload"
    assert runner.calls("gcloud") == []


def test_output_without_graded_rows_or_report_uploads_the_file(monitor, runner):
    runner.out("monitoring/2026-12-03.json")
    assert runner.run(script_of(monitor, "upload")).returncode == 0
    assert [p.name for p in runner.bucket.rglob("*") if p.is_file()] == ["2026-12-03.json"]


def test_a_denied_upload_fails(monitor, runner):
    runner.out("monitoring/2026-12-03.json")
    result = runner.run(script_of(monitor, "upload"), FAKE_GCLOUD_DENY="1")
    assert result.returncode == 1
    assert "HTTPError 403" in result.stderr


def test_the_metric_build_after_a_clean_run_builds_every_point(monitor, runner):
    result = runner.run(script_of(monitor, "metrics"), JOB_STATUS="success")
    assert result.returncode == 0, result.stderr
    (call,) = runner.calls("docker run")
    assert call.endswith("--work /out --out /out/timeseries.json")
    assert "--freshness-only" not in call


def test_the_metric_build_after_a_failed_drift_builds_freshness_only(monitor, runner):
    # The drift step failed (an Evidently error), so the job status is failure when this step runs.
    result = runner.run(script_of(monitor, "metrics"), JOB_STATUS="failure")
    assert result.returncode == 0, result.stderr
    (call,) = runner.calls("docker run")
    assert call.endswith("--out /out/timeseries.json --freshness-only")
    assert "building forecast_freshness_hours only" in result.stdout


@needs_jq
def test_the_metrics_are_posted_to_project_1_without_printing_the_token(monitor, runner):
    body = {"timeSeries": [{"metric": {"type": "custom.googleapis.com/brt/f1"}}, {"metric": {}}]}
    runner.out("timeseries.json", json.dumps(body))
    result = runner.run(script_of(monitor, "publish"))
    assert result.returncode == 0, result.stderr
    (call,) = runner.calls("curl")
    assert call.endswith("https://monitoring.googleapis.com/v3/projects/boston-resilience-twin/timeSeries")
    assert "-H Authorization: Bearer fake-token-123" in call and "--data @out/timeseries.json" in call
    assert json.loads(Path(f"{runner.log}.body").read_text()) == body
    assert "fake-token-123" not in result.stdout + result.stderr
    assert result.stdout.splitlines()[-1] == "wrote 2 metric points to project boston-resilience-twin"


@needs_jq
def test_no_point_posts_nothing(monitor, runner):
    runner.out("timeseries.json", '{"timeSeries": []}')
    result = runner.run(script_of(monitor, "publish"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "no metric point to write"
    assert runner.calls("curl") == [] and runner.calls("gcloud") == []


@needs_jq
def test_a_refused_metric_write_fails(monitor, runner):
    runner.out("timeseries.json", '{"timeSeries": [{}]}')
    result = runner.run(script_of(monitor, "publish"), FAKE_CURL_EXIT="22")
    assert result.returncode == 22
    assert "wrote" not in result.stdout


def test_no_decision_in_the_bucket_yet(monitor, runner):
    result = runner.run(script_of(monitor, "decisions"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "no decision in the bucket yet"


def test_every_decision_is_downloaded(monitor, runner):
    for name in ("latest.json", "2026-12-02.json", "2026-12-03.json"):
        runner.put(f"monitoring/decisions/{name}")
    runner.put("monitoring/2026-12-03.json")  # not a decision
    assert runner.run(script_of(monitor, "decisions")).returncode == 0
    assert sorted(p.name for p in (runner.work / "bucket/monitoring/decisions").iterdir()) == [
        "2026-12-02.json", "2026-12-03.json", "latest.json"]


def test_todays_decision_is_uploaded_dated_then_latest_and_read_back(monitor, runner):
    runner.put("monitoring/decisions/2026-12-01.json", "old")
    runner.out("monitoring/decisions/2026-12-03.json", '{"date": "2026-12-03"}')
    result = runner.run(script_of(monitor, "decisions"), DRY_RUN="false")
    assert result.returncode == 0, result.stderr
    uploads = [c for c in runner.calls("gcloud storage cp out/")]
    assert uploads == [f"gcloud storage cp out/monitoring/decisions/2026-12-03.json {BUCKET}/monitoring/decisions/2026-12-03.json",
                       f"gcloud storage cp out/monitoring/decisions/2026-12-03.json {BUCKET}/monitoring/decisions/latest.json"]
    copy = runner.work / "bucket/monitoring/decisions"
    assert sorted(p.name for p in copy.iterdir()) == ["2026-12-01.json", "2026-12-03.json", "latest.json"]
    assert (copy / "latest.json").read_text() == '{"date": "2026-12-03"}'


def test_a_dry_run_uploads_no_decision_but_plans_with_it(monitor, runner):
    runner.out("monitoring/decisions/2026-12-03.json", '{"date": "2026-12-03"}')
    result = runner.run(script_of(monitor, "decisions"), DRY_RUN="true")
    assert result.returncode == 0, result.stderr
    assert not runner.calls("gcloud storage cp out/")
    assert (runner.work / "bucket/monitoring/decisions/latest.json").read_text() == '{"date": "2026-12-03"}'


def test_a_denied_decision_upload_fails(monitor, runner):
    runner.out("monitoring/decisions/2026-12-03.json")
    assert runner.run(script_of(monitor, "decisions"), DRY_RUN="false", FAKE_GCLOUD_DENY="1").returncode != 0


# --- The runs list --------------------------------------------------------------------------------------------


def test_the_runs_list_reads_main_only(monitor, runner):
    result = runner.run(script_of(monitor, "runs"), FAKE_GH_RUNS='[{"status": "completed"}]')
    assert result.returncode == 0, result.stderr
    (call,) = runner.calls("gh run list")
    assert "--branch main" in call and "conclusion" in call
    assert json.loads((runner.work / "out/runs.json").read_text()) == [{"status": "completed"}]


# --- The dispatch ---------------------------------------------------------------------------------------------


@needs_jq
def test_a_quiet_day_dispatches_nothing(monitor, runner):
    runner.plan({"dispatch": False, "why": "the decision says no retrain"})
    result = runner.run(script_of(monitor, "dispatch"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "no dispatch: the decision says no retrain"
    assert runner.calls("gh") == [] and runner.outputs() == {}


@needs_jq
def test_a_dispatch_sends_reason_and_manifest_and_finds_its_run(monitor, runner):
    runner.plan(DISPATCH)
    result = runner.run(script_of(monitor, "dispatch"), FAKE_GH_RUNS=FOUND)
    assert result.returncode == 0, result.stderr
    (dispatched,) = runner.calls("gh workflow run")
    assert dispatched == (f"gh workflow run model.yml --repo {REPO} --ref main -f reason={DISPATCH['reason']} "
                          f"-f manifest={DISPATCH['manifest']}")
    assert all("--branch main" in call for call in runner.calls("gh run list"))
    assert runner.outputs() == {"dispatched": "true", "model_run_url": MODEL_URL}


@needs_jq
def test_a_run_not_found_within_a_minute_is_not_a_failure(monitor, runner):
    runner.plan(DISPATCH)
    result = runner.run(script_of(monitor, "dispatch"), FAKE_GH_RUNS="[]")
    assert result.returncode == 0, result.stderr
    assert len(runner.calls("gh run list")) == 12
    assert runner.outputs() == {"dispatched": "true", "model_run_url": ""}
    assert "model run: not found within a minute" in result.stdout


@needs_jq
def test_a_failed_runs_list_after_the_dispatch_still_records_the_dispatch(monitor, runner):
    runner.plan(DISPATCH)
    result = runner.run(script_of(monitor, "dispatch"), FAKE_GH_LIST_FAIL="1")
    assert result.returncode == 1
    assert runner.outputs()["dispatched"] == "true"
    assert "model.yml was dispatched" in result.stdout and "do not dispatch it again" in result.stdout


@needs_jq
def test_a_failed_dispatch_records_none(monitor, runner):
    runner.plan(DISPATCH)
    result = runner.run(script_of(monitor, "dispatch"), FAKE_GH_DISPATCH_EXIT="1")
    assert result.returncode == 1
    assert "dispatched" not in runner.outputs()
    assert runner.calls("gh run list") == []


# --- Notify Slack: the dispatch step's output reaches the message ---------------------------------------


def notify_script(monitor: dict) -> str:
    (job,) = monitor["jobs"].values()
    last = job["steps"][-1]
    assert last["name"] == "Notify Slack"
    return last["run"]


def run_notify(runner: Runner, script: str, dispatched: str) -> subprocess.CompletedProcess:
    """The step as GitHub runs it after a failed dispatch lookup: a dispatch plan, no model run link."""
    source = runner.work / "Monitoring" / "src"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.symlink_to(Path(monitoring.__file__).resolve().parents[1], target_is_directory=True)
    runner.plan(DISPATCH)
    return runner.run(script, JOB_STATUS="failure", MODEL_RUN_URL="", DISPATCHED=dispatched, DRY_RUN="false",
                      RUN_URL="https://github.com/o/r/actions/runs/9", SLACK_ALERT_WEBHOOK="",
                      OUTCOME_DISPATCH="failure")


def test_a_failed_lookup_after_a_dispatch_tells_slack_a_retrain_runs(monitor, runner):
    result = run_notify(runner, notify_script(monitor), dispatched="true")
    assert result.returncode == 0, result.stderr
    assert "Monitor workflow failed at: Dispatch model.yml" in result.stdout
    assert f"Retraining was triggered before the failure: {DISPATCH['reason']}" in result.stdout
    assert "No retrain was dispatched" not in result.stdout


def test_no_dispatch_output_tells_slack_none_was_dispatched(monitor, runner):
    result = run_notify(runner, notify_script(monitor), dispatched="")
    assert result.returncode == 0, result.stderr
    assert "No retrain was dispatched" in result.stdout


def test_the_notify_test_catches_a_dropped_dispatched_flag(monitor, runner):
    """Without the line that passes --dispatched, the failure message would again say no retrain ran."""
    script = "\n".join(line for line in notify_script(monitor).splitlines() if "--dispatched" not in line)
    result = run_notify(runner, script, dispatched="true")
    assert "No retrain was dispatched" in result.stdout
