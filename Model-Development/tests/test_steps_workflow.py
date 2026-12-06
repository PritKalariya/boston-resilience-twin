"""Checks on .github/workflows/model.yml and the script it calls (#112, ADR-032).

The compose test service mounts .github read-only, so these run in CI's required job too.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "model.yml"
SCRIPT = ROOT / ".github" / "scripts" / "in_image.sh"

READER = "ci-reader@boston-resilience-twin-p2.iam.gserviceaccount.com"
WRITER = "ci-writer@boston-resilience-twin-p2.iam.gserviceaccount.com"
PROVIDER = "projects/570429679915/locations/global/workloadIdentityPools/github/providers/github-oidc"


@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def steps(workflow) -> list[dict]:
    return workflow["jobs"]["pipeline"]["steps"]


def step(steps, name_start: str) -> dict:
    (found,) = [s for s in steps if s.get("name", "").startswith(name_start)]
    return found


def test_stub_outcome_is_gone():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "STUB_OUTCOME" not in text and "stub_outcome" not in text.replace("stubs", "")
    # The only dispatch inputs are the retrain's reason and manifest (#163); Monitoring/tests checks them.
    assert set(yaml.safe_load(text)[True]["workflow_dispatch"]["inputs"]) == {"reason", "manifest"}


def test_permissions_are_read_only_except_the_token_of_the_pipeline_job(workflow):
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["pipeline"]["permissions"] == {"contents": "read", "id-token": "write"}
    assert "permissions" not in workflow["jobs"]["changes"] and "permissions" not in workflow["jobs"]["model-ci"]


def test_every_action_is_pinned_to_a_full_commit_sha():
    uses = re.findall(r"uses:\s*(\S+)", WORKFLOW.read_text(encoding="utf-8"))
    assert uses and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in uses), uses
    assert any(u.startswith("google-github-actions/auth@") for u in uses)


def test_the_identities_and_the_provider_are_the_ones_of_project_2(steps):
    reader, writer = step(steps, "Authenticate to Google Cloud (ci-reader)"), step(steps, "Authenticate to Google Cloud (ci-writer)")
    assert reader["with"]["service_account"] == READER and writer["with"]["service_account"] == WRITER
    assert reader["with"]["workload_identity_provider"] == writer["with"]["workload_identity_provider"] == PROVIDER
    assert reader["if"] == "env.MAIN_RUN != 'true'" and writer["if"] == "env.MAIN_RUN == 'true'"
    assert writer["with"]["token_format"] == "access_token" and "token_format" not in reader["with"]
    assert "#131" in WORKFLOW.read_text(encoding="utf-8") and "ADR-030" in WORKFLOW.read_text(encoding="utf-8")


def test_the_pull_runs_the_script_with_the_setting_and_the_dispatched_manifest(workflow, steps):
    pull = step(steps, "Pull the training data")
    # #167, ADR-046: dvc_lock until go-live. The go-live pull request sets manifest and pins this assert to it,
    # so a later pull request that sets dvc_lock for the backtest has to change this test too.
    assert workflow["jobs"]["pipeline"]["env"]["DATA_SOURCE"] in ("dvc_lock", "manifest")
    assert pull["env"] == {"MANIFEST": "${{ inputs.manifest }}"}
    assert pull["timeout-minutes"] <= 10  # a stalled read must not hold the required check
    run = " ".join(pull["run"].replace("\\\n", " ").split())
    assert ('python .github/scripts/pull_training_data.py --source "$DATA_SOURCE" --manifest "$MANIFEST" '
            '--main-run "$MAIN_RUN" --out artifacts/manifest.json') in run
    assert 'echo "MANIFEST_ARGS=--manifest artifacts/manifest.json" >> "$GITHUB_ENV"' in run
    assert "dvc pull" not in run  # the script pulls the two files, never everything


def test_the_steps_that_record_or_read_the_data_version_get_the_pulled_manifest(steps):
    given = {s["name"] for s in steps if "$MANIFEST_ARGS" in s.get("run", "")}
    assert given == {"Check the data and record its version", "Train the baseline and the candidates", "Evaluate",
                     "Re-score the champion (main only)", "Reload check"}
    for name in given:
        assert step(steps, name)["run"].endswith("--artifacts artifacts $MANIFEST_ARGS")


def test_the_image_push_is_main_only_right_after_the_build_and_its_lock_check(steps):
    names = [s.get("name", "") for s in steps]
    assert names.index("Check the image against the lock") == names.index("Build the training image") + 1
    assert names.index("Push the image (main only)") == names.index("Check the image against the lock") + 1
    push = step(steps, "Push the image")
    assert push["if"] == "env.MAIN_RUN == 'true'"
    assert "--password-stdin" in push["run"] and "us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-train" in (
        WORKFLOW.read_text(encoding="utf-8"))
    assert "artifacts/image_digest.txt" in push["run"] and "RepoDigests" in push["run"]


def test_the_order_and_the_main_only_steps(steps):
    names = [s.get("name", "") for s in steps]
    order = ["Check the data", "Train the baseline", "Evaluate", "Re-score the champion (main only)", "Gates", "Reload check",
             "Registry push (main only)", "Set champion (main only)"]
    positions = [next(i for i, n in enumerate(names) if n.startswith(o)) for o in order]
    assert positions == sorted(positions)
    for name in ("Re-score the champion", "Registry push", "Set champion"):
        assert step(steps, name)["if"] == "env.MAIN_RUN == 'true'"
    assert "if" not in step(steps, "Reload check")  # every ref


def test_a_gate_failure_warns_on_a_pr_and_fails_on_main(steps):
    run = step(steps, "Gates")["run"]
    assert 'if [ "$code" = "1" ] && [ "$MAIN_RUN" != "true" ]; then' in run and "::warning::" in run
    assert "GITHUB_STEP_SUMMARY" in run and 'exit "$code"' in run and "exit_code=$code" in run


def test_every_step_runs_in_the_image_through_the_one_script(steps):
    runs = [s["run"] for s in steps if "in_image.sh" in s.get("run", "")]
    assert len(runs) == 9 and not any("docker run" in s.get("run", "") for s in steps)
    script = SCRIPT.read_text(encoding="utf-8")
    assert script.count("docker run") == 1 and "MLFLOW_TRACKING_URI" in script
    # --mount, not -v: a missing source fails instead of Docker creating a root-owned directory
    assert " -v " not in script and script.count("--mount") >= 9
    for source in ("labels.parquet", "features.parquet", "feature_catalog.csv", "dvc.lock"):
        assert re.search(rf"source=\S*{re.escape(source)},target=/app/\S*{re.escape(source)},readonly", script), source
    assert "source=$PWD/Model-Development/config,target=/app/Model-Development/config,readonly" in script
    for folder in ("runs", "mlruns", "reports"):
        assert f"source=$art/{folder},target=/app/Model-Development/{folder}" in script
    assert script.index('mkdir -p "${ARTIFACTS_DIR') < script.index("realpath")
    assert "--password" not in script and "TOKEN" not in script  # the image gets no credential


def test_the_change_filter_covers_the_data_inputs(workflow):
    run = workflow["jobs"]["changes"]["steps"][1]["run"]
    pattern = re.search(r"grep -qE '([^']+)'", run).group(1)
    for path in ("Model-Development/scripts/train.py", ".github/workflows/model.yml", ".github/scripts/in_image.sh",
                 ".github/scripts/pull_training_data.py", "Data-Pipeline/dvc.lock", "Data-Pipeline/config/feature_catalog.csv"):
        assert re.search(pattern, path), path
    for path in ("README.md", "Data-Pipeline/scripts/alerts.py", "Data-Pipeline/config/processing.csv"):
        assert not re.search(pattern, path), path


@pytest.fixture
def change_step(workflow, tmp_path):
    """The real `Did model files change?` script, run by bash with GitHub's default flags, with a git that
    prints the given files as the diff (or fails), on the event given. Returns the `model` output."""
    import os
    import shutil
    import subprocess

    if shutil.which("bash") is None:
        pytest.skip("bash is not installed")
    script = tmp_path / "step.sh"
    script.write_text(workflow["jobs"]["changes"]["steps"][1]["run"], encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    listing = tmp_path / "diff.txt"
    git = bin_dir / "git"
    git.write_text(f'#!/bin/sh\n[ -f "{listing}" ] || exit 128\ncat "{listing}"\n', encoding="utf-8")
    git.chmod(0o755)

    def run(files: list[str] | None, event: str = "pull_request") -> str:
        listing.unlink(missing_ok=True)
        if files is not None:
            listing.write_text("".join(f"{f}\n" for f in files), encoding="utf-8")
        output = tmp_path / "github_output"
        output.write_text("", encoding="utf-8")
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "EVENT": event,
               "PR_BASE": "base", "PUSH_BEFORE": "before", "GITHUB_OUTPUT": str(output)}
        done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)], cwd=tmp_path,
                              env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        (line,) = output.read_text(encoding="utf-8").splitlines()
        return line.removeprefix("model=")

    return run


@pytest.mark.parametrize("files", [
    ["Model-Development/README.md"],
    ["Model-Development/README.md", "Model-Development/docs/notes.md", "README.md", "docs/runbook/model-ci.md"],
    [],
])
def test_markdown_alone_under_model_development_skips_the_pipeline(change_step, files):
    assert change_step(files) == "false"
    assert change_step(files, event="push") == "false"


@pytest.mark.parametrize("files", [
    ["Model-Development/README.md", "Model-Development/scripts/train.py"],
    ["Model-Development/README.md", ".github/workflows/model.yml"],
    ["Model-Development/README.md", "Data-Pipeline/dvc.lock"],
    ["Model-Development/config/gates.csv"],
    ["Model-Development/README.md.bak"],
    ["Model-Development/scripts/md_helpers.py"],
])
def test_any_other_model_file_still_runs_the_pipeline(change_step, files):
    assert change_step(files) == "true"
    assert change_step(files, event="push") == "true"


def test_a_dispatch_or_a_diff_that_fails_runs_the_pipeline(change_step):
    assert change_step(["Model-Development/README.md"], event="workflow_dispatch") == "true"
    assert change_step(None) == "true"


@pytest.mark.parametrize(("moves", "edits", "expected"), [
    # git's rename detection would list only the new name, a .md file the filter drops
    ({"Model-Development/scripts/x.py": "Model-Development/docs/x.md"}, {}, "true"),
    # a file the filter names, moved to a path it does not name (outside Data-Pipeline/, so
    # test_ci_scope.py does not read the made-up path as a file this folder reads)
    ({"Data-Pipeline/dvc.lock": "archive/dvc.lock"}, {}, "true"),
    # the control: an edit of the README alone still skips with real git
    ({}, {"Model-Development/README.md": "# Model Development\n\nedited\n"}, "false"),
])
def test_a_moved_model_file_is_seen_under_its_old_name(workflow, tmp_path, moves, edits, expected):
    """The real step against a real git repository: a move is listed under both names (--no-renames)."""
    import os
    import shutil
    import subprocess

    if shutil.which("bash") is None or shutil.which("git") is None:
        pytest.skip("bash or git is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull}

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    files = {"Model-Development/scripts/x.py": "def train():\n    return 1\n" * 20,
             "Model-Development/README.md": "# Model Development\n",
             "Data-Pipeline/dvc.lock": "schema: '2.0'\nstages: {}\n" * 20}
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    git("init", "-q")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD")
    for old, new in moves.items():
        (repo / new).parent.mkdir(parents=True, exist_ok=True)
        git("mv", old, new)
    for name, text in edits.items():
        (repo / name).write_text(text, encoding="utf-8")
    git("commit", "-q", "-am", "change")
    if moves:  # the case is real only if git's default diff hides the old name
        assert set(git("diff", "--name-only", base, "HEAD").splitlines()) == set(moves.values())

    script = tmp_path / "step.sh"
    script.write_text(workflow["jobs"]["changes"]["steps"][1]["run"], encoding="utf-8")
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)], cwd=repo,
                          env={**env, "EVENT": "pull_request", "PR_BASE": base, "GITHUB_OUTPUT": str(output)},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert output.read_text(encoding="utf-8").splitlines() == [f"model={expected}"]


def test_the_aggregate_check_logic_is_unchanged(workflow):
    run = workflow["jobs"]["model-ci"]["steps"][0]["run"]
    for text in ('[ "$CHANGES" != "success" ]', '[ "$PIPELINE" = "success" ]', '[ "$PIPELINE" = "skipped" ]'):
        assert text in run
    assert workflow["jobs"]["model-ci"]["if"] == "always()"


def test_the_lock_check_diffs_the_whole_freeze_and_fails_on_any_difference(steps):
    lock = step(steps, "Check the image against the lock")
    assert "if" not in lock  # every ref: a pull request that breaks the lock fails before merge
    assert "in_image.sh pip --no-cache-dir freeze" in lock["run"]
    assert "diff <(grep -v '^#' Model-Development/requirements.lock)" in lock["run"] and "exit 1" in lock["run"]


def test_the_failed_step_names_slack_gets_are_real_step_names(steps):
    notify = step(steps, "Notify Slack")["run"]
    names = [s.get("name", "").replace(" (main only)", "") for s in steps]
    for named in re.findall(r'check "([^"]+)"', notify):
        assert any(n.startswith(named) for n in names), named
    assert "--failed-step" in notify and "--gates-exit" in notify


def test_each_failed_step_check_reads_its_own_steps_outcome(steps):
    """Each `check "<step>" "$VAR"` in Notify Slack reads that step's outcome, and every step with an id is
    checked, in step order: a step left out would reach Slack as "unknown (see the run)" when it fails."""
    notify = step(steps, "Notify Slack")
    names = [s.get("name", "").replace(" (main only)", "") for s in steps]
    checks = re.findall(r'check "([^"]+)" "\$(\w+)"', notify["run"])
    for named, var in checks:
        target = steps[next(i for i, n in enumerate(names) if n.startswith(named))]
        assert notify["env"].get(var) == "${{ steps.%s.outcome }}" % target["id"], named
    checked = [steps[next(i for i, n in enumerate(names) if n.startswith(named))]["id"] for named, _ in checks]
    assert checked == [s["id"] for s in steps if "id" in s], "every step with an id, in step order"


# --- Google credentials only in the three main-only registry steps (ADR-035) --------------------

REGISTRY_STEPS = ("Re-score the champion (main only)", "Registry push (main only)", "Set champion (main only)")


FLAG = "MOUNT_GCP_CREDENTIALS"
# The main-only steps run on a push or a dispatch on main, never on a pull request (#175 pins it).
MAIN_RUN = "${{ github.ref == 'refs/heads/main' && github.event_name != 'pull_request' }}"


def credential_problems(workflow: dict) -> list[str]:
    """Every place outside the three registry steps' `env:` that sets the credentials flag (#175).

    A `run:` script that names the flag sets it inline (`MOUNT_GCP_CREDENTIALS=1 bash ...`, `export`) or for
    every later step (`>> "$GITHUB_ENV"`), so any mention in a script is a problem, in every job."""
    problems = [f"workflow env sets {FLAG}"] if FLAG in (workflow.get("env") or {}) else []
    for job_id, job in (workflow.get("jobs") or {}).items():
        if FLAG in (job.get("env") or {}):
            problems.append(f"job {job_id} env sets {FLAG}")
        for index, item in enumerate(job.get("steps") or []):
            where = f"job {job_id} step {item.get('name') or item.get('id') or index}"
            if FLAG in str(item.get("run", "")):
                problems.append(f"{where} names {FLAG} in its run script")
            if FLAG in (item.get("env") or {}):
                allowed = job_id == "pipeline" and item.get("name") in REGISTRY_STEPS
                if not allowed or str(item["env"][FLAG]) != "1":
                    problems.append(f"{where} sets {FLAG} in its env")
    return problems


def test_only_the_three_registry_steps_mount_credentials(workflow, steps):
    assert credential_problems(workflow) == []
    flagged = [s["name"] for s in steps if FLAG in (s.get("env") or {})]
    assert sorted(flagged) == sorted(REGISTRY_STEPS)
    assert all(step(steps, name)["env"][FLAG] == "1" for name in REGISTRY_STEPS)
    assert all(step(steps, name)["if"] == "env.MAIN_RUN == 'true'" for name in REGISTRY_STEPS)


@pytest.mark.parametrize(("where", "change", "expected"), [
    ("run", "MOUNT_GCP_CREDENTIALS=1 bash .github/scripts/in_image.sh python x.py", "names MOUNT_GCP_CREDENTIALS in its run"),
    ("run", "export MOUNT_GCP_CREDENTIALS=1\nbash .github/scripts/in_image.sh python x.py", "in its run"),
    ("run", 'echo "MOUNT_GCP_CREDENTIALS=1" >> "$GITHUB_ENV"', "in its run"),
    ("step env", {"MOUNT_GCP_CREDENTIALS": "1"}, "Evaluate sets MOUNT_GCP_CREDENTIALS in its env"),
    ("job env", {"MOUNT_GCP_CREDENTIALS": "1"}, "job pipeline env sets"),
    ("workflow env", {"MOUNT_GCP_CREDENTIALS": "1"}, "workflow env sets"),
    ("other job", {"MOUNT_GCP_CREDENTIALS": "1"}, "job changes step"),
])
def test_the_flag_set_anywhere_else_is_named(workflow, where, change, expected):
    """#175: the flag set inline in `run:`, through $GITHUB_ENV, or in any other env block fails."""
    import copy

    changed = copy.deepcopy(workflow)
    pipeline = changed["jobs"]["pipeline"]
    evaluate = step(pipeline["steps"], "Evaluate")
    if where == "run":
        evaluate["run"] = change
    elif where == "step env":
        evaluate["env"] = change
    elif where == "job env":
        pipeline["env"] = {**pipeline["env"], **change}
    elif where == "workflow env":
        changed["env"] = change
    else:
        changed["jobs"]["changes"]["steps"][1]["env"] = change
    problems = credential_problems(changed)
    assert len(problems) == 1 and expected in problems[0], problems


def test_main_run_is_pinned_and_set_nowhere_else(workflow):
    """#175: the expression that keeps the registry steps and ci-writer off pull requests."""
    assert workflow["jobs"]["pipeline"]["env"]["MAIN_RUN"] == MAIN_RUN
    assert "MAIN_RUN" not in (workflow.get("env") or {})
    for job_id, job in workflow["jobs"].items():
        assert job_id == "pipeline" or "MAIN_RUN" not in (job.get("env") or {}), job_id
        for item in job.get("steps") or []:
            assert "MAIN_RUN" not in (item.get("env") or {}), item.get("name")
            assert not re.search(r"MAIN_RUN=|MAIN_RUN\S*\s*>>", str(item.get("run", ""))), item.get("name")


def test_the_script_never_mounts_the_workspace():
    script = SCRIPT.read_text(encoding="utf-8")
    sources = re.findall(r"source=([^,\"]+)", script)
    assert sources and all(s != "$PWD" and s.rstrip("/") != "$PWD" for s in sources), sources
    assert all(not s.startswith("$PWD") or s.startswith(("$PWD/Data-Pipeline/", "$PWD/Model-Development/config"))
               for s in sources), sources


def test_the_credentials_file_stays_out_of_the_image():
    """.gitignore names it too; the compose test service does not mount .gitignore, so it is not read here."""
    ignore = (ROOT / "Model-Development" / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
    assert "gha-creds-*.json" in ignore and "**/gha-creds-*.json" in ignore


@pytest.fixture
def fake_docker(tmp_path):
    """in_image.sh run with a docker that records its arguments instead of starting a container."""
    import os
    import shutil
    import subprocess

    if shutil.which("bash") is None:
        pytest.skip("bash is not installed")
    bin_dir, record = tmp_path / "bin", tmp_path / "docker_args.txt"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{record}"\n', encoding="utf-8")
    docker.chmod(0o755)

    def run(**env_changes):
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "IMAGE": "brt-train:test",
               "ARTIFACTS_DIR": str(tmp_path / "artifacts")}
        env.pop("MOUNT_GCP_CREDENTIALS", None)
        env.update(env_changes)
        record.unlink(missing_ok=True)
        done = subprocess.run(["bash", str(SCRIPT), "python", "-c", "pass"], cwd=tmp_path, env=env,
                              capture_output=True, text=True, timeout=60)
        args = record.read_text(encoding="utf-8").splitlines() if record.exists() else None
        return done, args

    return run


def test_no_credentials_without_the_flag(fake_docker, tmp_path):
    creds = tmp_path / "gha-creds-x.json"
    creds.write_text("{}", encoding="utf-8")
    done, args = fake_docker(GOOGLE_APPLICATION_CREDENTIALS=str(creds))  # exported by the auth step, flag unset
    assert done.returncode == 0, done.stderr
    assert not any("/run/gcp" in a or "gha-creds" in a or a.startswith("GOOGLE_APPLICATION_CREDENTIALS") for a in args)


def test_the_flag_mounts_the_file_read_only(fake_docker, tmp_path):
    creds = tmp_path / "gha-creds-x.json"
    creds.write_text("{}", encoding="utf-8")
    done, args = fake_docker(MOUNT_GCP_CREDENTIALS="1", GOOGLE_APPLICATION_CREDENTIALS=str(creds))
    assert done.returncode == 0, done.stderr
    assert f"type=bind,source={creds.resolve()},target=/run/gcp/credentials.json,readonly" in args
    assert "GOOGLE_APPLICATION_CREDENTIALS=/run/gcp/credentials.json" in args
    assert args.index("brt-train:test") > args.index("GOOGLE_APPLICATION_CREDENTIALS=/run/gcp/credentials.json")


@pytest.mark.parametrize("creds", ["", "missing.json"])
def test_the_flag_without_a_file_exits_2_and_runs_nothing(fake_docker, tmp_path, creds):
    done, args = fake_docker(MOUNT_GCP_CREDENTIALS="1",
                             GOOGLE_APPLICATION_CREDENTIALS=str(tmp_path / creds) if creds else "")
    assert done.returncode == 2 and args is None
    assert "names no file" in done.stderr
