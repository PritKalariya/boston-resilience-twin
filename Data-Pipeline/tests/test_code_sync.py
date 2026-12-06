import ast
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import alerts
import code_sync
from code_sync import NONE, REBUILD, RECREATE, SyncFailed, copied_files, image_inputs, parse_runs, plan, sync

OLD, NEW = "a" * 40, "b" * 40
WEBHOOK = "https://hooks.slack.com/services/T000/B000/xyz"
AS_AIRFLOW = ["runuser", "-u", "airflow", "--", "env", "HOME=/nonexistent"]
NO_RUNS = "No data found"
RUNNING = json.dumps([{"dag_id": "daily_pipeline", "run_id": "manual__2026-11-30T17:00:00+00:00", "state": "running"}])
QUEUED = json.dumps([{"dag_id": "daily_pipeline", "run_id": "manual__2026-11-30T16:59:30+00:00", "state": "queued"}])
# The one COPY line of the real airflow.Dockerfile, which the test service does not mount.
REAL_COPY = "COPY --chown=airflow:0 Data-Pipeline/requirements.txt /opt/airflow/requirements.txt\n"
PS = ["docker", "compose", "ps", "--status", "running", "--quiet", "airflow-scheduler"]
LIST_QUEUED = ["docker", "compose", "exec", "-T", "airflow-scheduler",
               "airflow", "dags", "list-runs", "daily_pipeline", "--state", "queued", "-o", "json"]
LIST_RUNS = ["docker", "compose", "exec", "-T", "airflow-scheduler",
             "airflow", "dags", "list-runs", "daily_pipeline", "--state", "running", "-o", "json"]
CHECK = [PS, LIST_QUEUED, LIST_RUNS]  # one run check
BUILD = ["docker", "compose", "build"]
UP = ["docker", "compose", "up", "-d", "--wait"]
PRUNE = ["docker", "image", "prune", "-f"]


def done(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


class Host:
    """A scripted VM host: answers each command code_sync runs and records it. `runs` and `queued` give
    the running and the queued list-runs answers in order (the last one repeats); `unknown` holds commits
    git does not know."""

    def __init__(self, *, branch="main", head=OLD, new=NEW, pull_error="", changed=(), up=True,
                 runs=(NO_RUNS,), runs_error="", queued=(NO_RUNS,), queued_error="", ps_error="",
                 build_error="", build_timeout=False, up_error="", up_timeout=False, unknown=()):
        self.branch, self.head, self.new = branch, head, new
        self.pull_error, self.changed = pull_error, list(changed)
        self.up, self.runs, self.runs_error, self.ps_error = up, list(runs), runs_error, ps_error
        self.queued, self.queued_error = list(queued), queued_error
        self.build_error, self.build_timeout, self.up_error = build_error, build_timeout, up_error
        self.up_timeout = up_timeout
        self.unknown = set(unknown)
        self.calls = []

    def __call__(self, args, **kwargs):
        args = list(args)
        self.calls.append((args, kwargs))
        if "git" in args:
            assert args[:6] == AS_AIRFLOW, args  # git always runs as the checkout's owner
            sub = args[args.index("git") + 3:]  # after `git -C <repo>`
            if sub == ["rev-parse", "--abbrev-ref", "HEAD"]:
                return done(args, stdout=f"{self.branch}\n")
            if sub == ["rev-parse", "HEAD"]:
                return done(args, stdout=f"{self.head}\n")
            if sub == ["pull", "--ff-only", "--quiet", "origin", "main"]:
                if self.pull_error:
                    return done(args, 1, stderr=self.pull_error)
                self.head = self.new
                return done(args)
            if sub[:2] == ["diff", "--name-only"]:
                if sub[2] in self.unknown:
                    return done(args, 128, stderr=f"fatal: bad object {sub[2]}\n")
                return done(args, stdout="".join(f"{path}\n" for path in self.changed))
        if args == PS:
            return done(args, 1 if self.ps_error else 0, stdout="0f1e2d3c\n" if self.up else "", stderr=self.ps_error)
        if args == LIST_RUNS:
            if self.runs_error:
                return done(args, 1, stderr=self.runs_error)
            return done(args, stdout=self.runs.pop(0) if len(self.runs) > 1 else self.runs[0])
        if args == LIST_QUEUED:
            if self.queued_error:
                return done(args, 1, stderr=self.queued_error)
            return done(args, stdout=self.queued.pop(0) if len(self.queued) > 1 else self.queued[0])
        if args == BUILD:
            if self.build_timeout:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return done(args, 1 if self.build_error else 0, stderr=self.build_error)
        if args[:5] == UP:
            if self.up_timeout:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return done(args, 1 if self.up_error else 0, stderr=self.up_error)
        if args == PRUNE:
            return done(args, stdout="Total reclaimed space: 0B\n")
        raise AssertionError(f"unexpected command {args}")

    def docker(self):
        return [args for args, _ in self.calls if args[0] == "docker"]

    def ups(self):
        return [args for args in self.docker() if args[:5] == UP]

    def pulled(self):
        return any("pull" in args for args, _ in self.calls)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / ".env").write_text(
        f"AIRFLOW_UID=50000\nPOSTGRES_PASSWORD='secret123'\nSLACK_ALERT_WEBHOOK='{WEBHOOK}'\n")
    return tmp_path / "repo"


@pytest.fixture
def state(tmp_path):
    """A state folder whose record says the stack was built from OLD, as after an earlier sync."""
    state = tmp_path / "state"
    assert code_sync.write_built(state, OLD) is None
    return state


def built(state):
    return (state / code_sync.BUILT_FILE).read_text().strip()


def recorder():
    sent = []

    def post(url, message):
        sent.append((url, message))

    post.sent = sent
    return post


# ---- what the Dockerfile copies, and the plan ----

def test_copied_files_reads_copy_and_add_sources():
    text = (
        "# COPY in a comment is not an instruction\n"
        + REAL_COPY
        + 'COPY ["Data-Pipeline/constraints.txt", "/opt/airflow/"]\n'
        + "ADD ./config/settings.csv /opt/\n"
        + "copy a.txt b.txt \\\n    /opt/both/\n"
        + "COPY --from=builder /opt/venv /opt/venv\n"
    )
    assert copied_files(text) == [
        "Data-Pipeline/requirements.txt", "Data-Pipeline/constraints.txt", "config/settings.csv", "a.txt", "b.txt",
    ]


def test_image_inputs_read_the_pulled_dockerfile(tmp_path):
    assert image_inputs(tmp_path) == list(code_sync.STACK_FILES)  # no Dockerfile: the fixed files only
    (tmp_path / "airflow.Dockerfile").write_text("FROM apache/airflow:3.3.2-python3.12\n" + REAL_COPY)
    assert image_inputs(tmp_path) == [*code_sync.STACK_FILES, "Data-Pipeline/requirements.txt"]


@pytest.mark.parametrize("changed, expected", [
    ([], NONE),
    (["Data-Pipeline/scripts/alerts.py", "Data-Pipeline/dags/daily_pipeline.py", "docs/runbook.md"], NONE),
    (["docker-compose.yaml"], REBUILD),
    (["airflow.Dockerfile"], REBUILD),
    (["airflow.Dockerfile.dockerignore"], REBUILD),
    (["Data-Pipeline/requirements.txt"], REBUILD),
    (["Model-Development/requirements.txt"], REBUILD),  # "a requirements file" (#162); a no-op rebuild is cheap
    ([".dvcignore"], RECREATE),
    (["docker-compose.yaml", ".dvcignore"], RECREATE),  # the recreate also builds
    (["Data-Pipeline/.dvcignore"], NONE),  # only the repo root's file is mounted on its own
])
def test_plan(changed, expected):
    assert plan(changed) == expected


def test_plan_follows_what_the_dockerfile_copies():
    inputs = [*code_sync.STACK_FILES, "Data-Pipeline/constraints.txt", "config/", "scripts/*.sh"]
    assert plan(["Data-Pipeline/constraints.txt"], inputs) == REBUILD
    assert plan(["config/settings.csv"], inputs) == REBUILD  # a copied directory
    assert plan(["scripts/entry.sh"], inputs) == REBUILD  # a copied glob
    assert plan(["configs/other.csv"], inputs) == NONE
    assert plan(["anything/at/all.py"], [*code_sync.STACK_FILES, "."]) == REBUILD  # COPY . copies everything


# ---- the sync ----

def test_up_to_date_builds_nothing(repo, state, caplog):
    host = Host(new=OLD)
    with caplog.at_level(logging.INFO):
        assert sync(repo, run=host, post=recorder(), state_dir=state) == 0
    assert host.docker() == CHECK  # only the run check
    assert "main is up to date at aaaaaaa" in caplog.text
    assert built(state) == OLD


def test_git_pulls_main_fast_forward_only_as_the_checkout_owner(repo, state):
    host = Host(changed=["README.md"])
    assert sync(repo, run=host, post=recorder(), state_dir=state) == 0
    pull = next(args for args, _ in host.calls if "pull" in args)
    assert pull == [*AS_AIRFLOW, "git", "-C", str(repo), "pull", "--ff-only", "--quiet", "origin", "main"]


def test_a_code_only_change_needs_no_rebuild_and_moves_the_record(repo, state, caplog):
    host = Host(changed=["Data-Pipeline/scripts/alerts.py", "Data-Pipeline/dags/daily_pipeline.py"])
    post = recorder()
    with caplog.at_level(logging.INFO):
        assert sync(repo, run=host, post=post, state_dir=state) == 0
    assert host.docker() == CHECK
    assert post.sent == []
    assert "2 files changed since the build at aaaaaaa: none" in caplog.text
    assert built(state) == NEW


def test_an_image_change_builds_then_checks_for_a_run_then_recreates(repo, state):
    host = Host(changed=["Data-Pipeline/requirements.txt"])
    assert sync(repo, run=host, post=recorder(), state_dir=state) == 0
    assert host.docker() == [*CHECK, BUILD, *CHECK, UP, PRUNE]
    assert all(kwargs["cwd"] == repo for args, kwargs in host.calls if args[0] == "docker")
    timeouts = {tuple(args[:3]): kwargs["timeout"] for args, kwargs in host.calls if args[0] == "docker"}
    assert timeouts[("docker", "compose", "build")] == code_sync.BUILD_TIMEOUT_SECONDS
    assert timeouts[("docker", "compose", "up")] == code_sync.UP_TIMEOUT_SECONDS
    assert built(state) == NEW


def test_a_dvcignore_change_recreates_every_container(repo, state):
    host = Host(changed=[".dvcignore"])
    assert sync(repo, run=host, post=recorder(), state_dir=state) == 0
    assert host.ups() == [UP + ["--force-recreate"]]


# Review of #200, finding 3: the pull no longer swaps the code under a running run.
def test_a_running_run_postpones_the_whole_sync(repo, state):
    host = Host(changed=["Data-Pipeline/scripts/feature_table.py"], runs=(RUNNING,))
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert not host.pulled() and host.head == OLD
    assert host.docker() == CHECK
    assert ("daily_pipeline has a run queued or in progress (manual__2026-11-30T17:00:00+00:00 is running), "
            "so the pull waits for the next 17:00") in post.sent[0][1]


# Review of #200, round 3 (Prit, for Srikar): a queued run starts on its own, so it waits the sync too.
def test_a_queued_run_postpones_the_whole_sync(repo, state):
    host = Host(changed=["Data-Pipeline/scripts/feature_table.py"], queued=(QUEUED,))
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert not host.pulled() and host.docker() == CHECK
    assert "(manual__2026-11-30T16:59:30+00:00 is queued), so the pull waits for the next 17:00" in post.sent[0][1]


def test_with_the_stack_down_nothing_runs_and_the_pull_goes_ahead(repo, state):
    host = Host(up=False, changed=["Data-Pipeline/scripts/feature_table.py"])
    assert sync(repo, run=host, post=recorder(), state_dir=state) == 0
    assert host.pulled()
    assert LIST_QUEUED not in host.docker() and LIST_RUNS not in host.docker()  # no scheduler to ask


@pytest.mark.parametrize("host_args, message", [
    ({"runs_error": 'service "airflow-scheduler" is restarting\n'}, "could not check for a running daily_pipeline run"),
    ({"queued_error": 'service "airflow-scheduler" is restarting\n'}, "could not check for a queued daily_pipeline run"),
    ({"ps_error": "Cannot connect to the Docker daemon at unix:///var/run/docker.sock\n"},
     "could not tell whether the stack is up"),
])
def test_runs_that_cannot_be_read_postpone_the_sync(repo, state, host_args, message):
    host = Host(changed=["README.md"], **host_args)
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert not host.pulled()
    assert message in post.sent[0][1] and "the sync waits for the next 17:00" in post.sent[0][1]


# Review of #200, finding 2: a run started during the build is no longer killed.
def test_a_run_started_during_the_build_postpones_only_the_recreate(repo, state):
    host = Host(changed=["Data-Pipeline/requirements.txt"], runs=(NO_RUNS, RUNNING))
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert host.docker() == [*CHECK, BUILD, *CHECK]  # built, not recreated
    assert "so the recreate (the image is built) waits for the next 17:00" in post.sent[0][1]
    assert built(state) == OLD  # still due


def test_a_run_queued_during_the_build_postpones_only_the_recreate(repo, state):
    host = Host(changed=["Data-Pipeline/requirements.txt"], queued=(NO_RUNS, QUEUED))
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert host.docker() == [*CHECK, BUILD, *CHECK] and not host.ups()
    assert "is queued), so the recreate (the image is built) waits for the next 17:00" in post.sent[0][1]
    assert built(state) == OLD


# Review of #200, finding 1: a postponed or failed rebuild is retried until it goes through.
def test_a_postponed_rebuild_is_retried_at_the_next_sync(repo, state):
    day1 = Host(changed=["Data-Pipeline/requirements.txt"], runs=(NO_RUNS, RUNNING))
    assert sync(repo, run=day1, post=recorder(), state_dir=state) == 1 and not day1.ups()
    day2 = Host(head=NEW, new=NEW, changed=["Data-Pipeline/requirements.txt"])  # nothing new on main
    assert sync(repo, run=day2, post=recorder(), state_dir=state) == 0
    assert day2.ups() == [UP]
    assert built(state) == NEW


def test_a_failed_build_is_retried_and_alerted_every_evening(repo, state):
    posts = []
    for day in range(2):
        host = Host(head=OLD if day == 0 else NEW, changed=["Data-Pipeline/requirements.txt"],
                    build_error="ERROR: pip: read timed out\n")
        post = recorder()
        assert sync(repo, run=host, post=post, state_dir=state) == 1
        posts += post.sent
        assert built(state) == OLD
    assert len(posts) == 2 and all("`docker compose build` failed (ERROR: pip: read timed out)" in m for _, m in posts)
    day3 = Host(head=NEW, changed=["Data-Pipeline/requirements.txt"])
    assert sync(repo, run=day3, post=recorder(), state_dir=state) == 0
    assert built(state) == NEW


def test_a_failed_recreate_keeps_the_record_and_alerts(repo, state):
    host = Host(changed=["docker-compose.yaml"], up_error="dependency failed to start: container airflow-scheduler is unhealthy\n")
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert PRUNE not in host.docker()
    assert "(dependency failed to start: container airflow-scheduler is unhealthy)" in post.sent[0][1]
    assert built(state) == OLD


def test_a_hung_build_is_an_alert(repo, state):
    host = Host(changed=["airflow.Dockerfile"], build_timeout=True)
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert "`docker compose build` did not finish in 25 minutes" in post.sent[0][1]
    assert not host.ups()


# #162 (ADR-040, amended by ADR-048): on airflow-vm, the recreate ran past the old 5-minute limit on
# 2026-12-01, the first after three weeks stopped, and on 2026-12-04, right after a build. A hung recreate
# alerts and keeps the record, so the next 17:00 plans the same rebuild.
def test_a_hung_recreate_is_an_alert_and_is_planned_again(repo, state):
    host = Host(changed=["Data-Pipeline/requirements.txt"], up_timeout=True)
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert "`docker compose up -d --wait` did not finish in 10 minutes" in post.sent[0][1]
    assert PRUNE not in host.docker()
    assert built(state) == OLD
    day2 = Host(head=NEW, changed=["Data-Pipeline/requirements.txt"])
    assert sync(repo, run=day2, post=recorder(), state_dir=state) == 0
    assert day2.docker() == [*CHECK, BUILD, *CHECK, UP, PRUNE]
    assert built(state) == NEW


# ADR-040, amended by ADR-048: from 17:00, a sync with every command at its limit, and then one Slack alert,
# ends before 18:00 (the 18:05 run) and inside the service's TimeoutStartSec, so systemd never kills
# it first. A rebuild runs every command the sync has, so it is the longest.
def test_every_step_at_its_limit_ends_before_18_00(repo, state):
    host = Host(changed=["Data-Pipeline/requirements.txt"])
    assert sync(repo, run=host, post=recorder(), state_dir=state) == 0
    assert host.docker() == [*CHECK, BUILD, *CHECK, UP, PRUNE]
    longest = sum(kwargs["timeout"] for _, kwargs in host.calls) + alerts.SLACK_TIMEOUT_SECONDS
    startup = Path(__file__).resolve().parents[2] / "Deployment" / "terraform" / "startup.sh"
    backstop = re.search(r"^TimeoutStartSec=(\d+)min$", startup.read_text(encoding="utf-8"), re.MULTILINE)
    assert backstop, "startup.sh's brt-code-sync.service has no TimeoutStartSec=<n>min line"
    assert longest < 60 * 60
    assert longest < int(backstop.group(1)) * 60


@pytest.mark.parametrize("env", [None, ""])
def test_no_env_file_postpones_the_rebuild(repo, state, env):
    if env is None:
        (repo / ".env").unlink()
    else:
        (repo / ".env").write_text(env)
    host = Host(changed=["docker-compose.yaml"])
    assert sync(repo, run=host, post=recorder(), state_dir=state) == 1
    assert BUILD not in host.docker() and not host.ups()
    assert built(state) == OLD


def test_a_record_git_does_not_know_rebuilds_and_recreates(repo, state):
    (state / code_sync.BUILT_FILE).write_text("c" * 40 + "\n")
    host = Host(changed=["README.md"], unknown={"c" * 40})
    assert sync(repo, run=host, post=recorder(), state_dir=state) == 0
    assert host.ups() == [UP + ["--force-recreate"]]
    assert built(state) == NEW


# Review of #200, round 2 (Prit, 6): the first sync, after the operator's manual pull, no longer
# trusts that the running image matches the checkout. Main changed its inputs several times.
def test_a_missing_record_rebuilds_and_recreates(repo, tmp_path, caplog):
    fresh = tmp_path / "fresh"
    host = Host(new=OLD)  # nothing new on main either
    with caplog.at_level(logging.INFO):
        assert sync(repo, run=host, post=recorder(), state_dir=fresh) == 0
    assert host.docker() == [*CHECK, BUILD, *CHECK, UP + ["--force-recreate"], PRUNE]
    assert "no record of the last build" in caplog.text
    assert not any("diff" in args for args, _ in host.calls)  # nothing to diff from
    assert built(fresh) == OLD


@pytest.mark.parametrize("content", [b"not a commit\n", b"\xff\xfe not text"])
def test_an_unreadable_record_rebuilds_and_recreates(repo, state, caplog, content):
    (state / code_sync.BUILT_FILE).write_bytes(content)
    host = Host(new=OLD)
    with caplog.at_level(logging.WARNING):
        assert sync(repo, run=host, post=recorder(), state_dir=state) == 0
    assert "treating the record as missing" in caplog.text
    assert host.ups() == [UP + ["--force-recreate"]]
    assert built(state) == OLD


def test_the_record_is_replaced_whole(state):
    assert code_sync.write_built(state, NEW) is None
    assert (state / code_sync.BUILT_FILE).read_text() == NEW + "\n"
    assert [p.name for p in state.iterdir()] == [code_sync.BUILT_FILE]  # no temp file left


def test_a_record_that_cannot_be_written_returns_why(tmp_path, caplog):
    blocker = tmp_path / "state"
    blocker.write_text("a file where the folder should be")
    with caplog.at_level(logging.WARNING):
        assert code_sync.write_built(blocker, NEW)  # the reason, for the caller's alert
    assert "cannot write" in caplog.text


# Review of #200, round 2 (Srikar): a record that cannot be written no longer loses a pending
# rebuild in silence. His test, with the asserts flipped.
def test_a_record_that_cannot_be_written_alerts_and_the_next_sync_still_rebuilds(repo, tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x")
    state = blocked / "state"  # mkdir under a file fails
    day1 = Host(changed=["Data-Pipeline/requirements.txt"], runs=(NO_RUNS, RUNNING))
    assert sync(repo, run=day1, post=recorder(), state_dir=state) == 1
    day2 = Host(head=NEW, new=NEW, changed=["Data-Pipeline/requirements.txt"])
    post = recorder()
    assert sync(repo, run=day2, post=post, state_dir=state) == 0  # the sync's work stands
    assert day2.ups() == [UP + ["--force-recreate"]]  # rebuilt: no record says it was built before
    [(_, message)] = post.sent
    assert "the stack is synced at bbbbbbb, but the record of the build could not be written" in message
    # Review of #200, round 3 (Prit): the alert says what that costs until the record can be written.
    assert ("with no readable record, every 17:00 rebuilds and recreates every container, "
            "Postgres included, until it can be written") in message


def test_a_record_that_cannot_be_replaced_alerts_with_the_older_one(repo, state, monkeypatch):
    monkeypatch.setattr(code_sync, "write_built", lambda state_dir, commit: "[Errno 28] No space left on device")
    post = recorder()
    assert sync(repo, run=Host(changed=["Data-Pipeline/requirements.txt"]), post=post, state_dir=state) == 0
    [(_, message)] = post.sent
    assert ("could not be written ([Errno 28] No space left on device): the record still says aaaaaaa, "
            "so the next sync plans from there and may rebuild again") in message


def test_a_failed_pull_alerts_and_touches_nothing(repo, state):
    host = Host(pull_error="fatal: Not possible to fast-forward, aborting.\n")
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert host.docker() == CHECK
    assert not any("diff" in args for args, _ in host.calls)
    [(url, message)] = post.sent
    assert url == WEBHOOK
    assert message == ("brt-code-sync on airflow-vm: git pull --ff-only failed "
                       "(fatal: Not possible to fast-forward, aborting.); the checkout is still at aaaaaaa")


def test_another_branch_is_not_pulled(repo, state):
    host = Host(branch="162-try-on-the-vm")
    post = recorder()
    assert sync(repo, run=host, post=post, state_dir=state) == 1
    assert not host.pulled() and host.docker() == []
    assert "the checkout is on '162-try-on-the-vm', not main" in post.sent[0][1]


def test_a_missing_command_is_an_alert(repo, state):
    def no_runuser(args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", args[0])

    post = recorder()
    assert sync(repo, run=no_runuser, post=post, state_dir=state) == 1
    assert "could not run `git -C" in post.sent[0][1]


# Review of #200, round 2 (Prit, for Srikar): an error that is not a SyncFailed alerts too.
def test_an_unexpected_error_alerts_and_exits_1(repo, state, caplog):
    def broken(args, **kwargs):
        raise ValueError("a bug")

    post = recorder()
    with caplog.at_level(logging.ERROR):
        assert sync(repo, run=broken, post=post, state_dir=state) == 1
    assert "code sync failed unexpectedly: ValueError: a bug" in post.sent[0][1]
    assert "Traceback" in caplog.text  # the journal keeps the details


# ---- the alert channel ----

@pytest.mark.parametrize("line, expected", [
    (f"SLACK_ALERT_WEBHOOK='{WEBHOOK}'", WEBHOOK),
    (f"SLACK_ALERT_WEBHOOK={WEBHOOK}", WEBHOOK),
    ("SLACK_ALERT_WEBHOOK=''", None),  # an optional secret with no version (ADR-034)
    ("SLACK_ALERT_WEBHOOK='https://example.org/hook'", None),  # not a Slack webhook
    ("OTHER='x'", None),
])
def test_the_webhook_comes_from_the_env_file(tmp_path, line, expected):
    (tmp_path / ".env").write_text(f"AIRFLOW_UID=50000\n{line}\n")
    assert code_sync.webhook_from_env(tmp_path) == expected


def test_without_a_webhook_the_alert_is_in_the_journal_only(repo, state, caplog):
    (repo / ".env").write_text("AIRFLOW_UID=50000\nSLACK_ALERT_WEBHOOK=''\n")
    post = recorder()
    with caplog.at_level(logging.WARNING):
        assert sync(repo, run=Host(pull_error="fatal: unable to access GitHub\n"), post=post, state_dir=state) == 1
    assert post.sent == []
    assert "ALERT git pull --ff-only failed (fatal: unable to access GitHub)" in caplog.text
    assert "the alert is in the journal only" in caplog.text


def test_the_webhook_is_never_logged(repo, state, caplog):
    with caplog.at_level(logging.DEBUG):
        sync(repo, run=Host(pull_error="fatal: boom\n"), post=recorder(), state_dir=state)
    assert "hooks.slack.com" not in caplog.text


def test_a_refused_alert_is_logged_not_raised(repo, state, caplog):
    def refused(url, message):
        raise alerts.AlertNotSent("Slack refused the alert: HTTP 404 Not Found")

    with caplog.at_level(logging.ERROR):
        assert sync(repo, run=Host(pull_error="fatal: boom\n"), post=refused, state_dir=state) == 1
    assert "could not send the alert: Slack refused the alert: HTTP 404" in caplog.text


def test_an_undecodable_env_file_leaves_the_alert_in_the_journal(repo, state, caplog):
    (repo / ".env").write_bytes(b"SLACK_ALERT_WEBHOOK='\xff\xfe'\n")
    post = recorder()
    with caplog.at_level(logging.WARNING):
        assert sync(repo, run=Host(pull_error="fatal: boom\n"), post=post, state_dir=state) == 1
    assert post.sent == []
    assert "the alert is in the journal only" in caplog.text


def test_an_unexpected_send_error_is_logged_by_its_type_only(repo, state, caplog):
    def broken(url, message):
        raise RuntimeError(f"could not post to {url}")

    with caplog.at_level(logging.ERROR):
        assert sync(repo, run=Host(pull_error="fatal: boom\n"), post=broken, state_dir=state) == 1
    assert "could not send the alert: RuntimeError" in caplog.text
    assert "hooks.slack.com" not in caplog.text


def test_alerts_use_the_pipeline_slack_sender_by_default(repo, state, monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "post_to_slack", lambda url, message: sent.append(message))
    assert sync(repo, run=Host(pull_error="fatal: boom\n"), state_dir=state) == 1
    assert sent == ["brt-code-sync on airflow-vm: git pull --ff-only failed (fatal: boom); the checkout is still at aaaaaaa"]


# ---- list-runs output, main, and the host's Python ----

def test_parse_runs():
    assert parse_runs("No data found\n") == []
    assert parse_runs("") == []
    runs = json.dumps([{"run_id": "scheduled__x"}, {"run_id": "manual__y"}], indent=4)
    assert parse_runs("UserWarning: something\n" + runs) == ["scheduled__x", "manual__y"]
    log_line = "[2026-11-24T22:30:01.123+0000] {dagbag.py:588} INFO - Filling up the DagBag\n"
    assert parse_runs(log_line + runs) == ["scheduled__x", "manual__y"]
    with pytest.raises(SyncFailed, match="could not read the daily_pipeline runs"):
        parse_runs("Traceback (most recent call last):")


def test_main_returns_the_sync_exit_code_and_takes_the_state_dir(repo, state, monkeypatch):
    monkeypatch.setattr(code_sync.subprocess, "run", Host(new=OLD))
    assert code_sync.main(["--repo", str(repo), "--state-dir", str(state)]) == 0
    assert built(state) == OLD
    monkeypatch.setattr(code_sync.subprocess, "run", Host(pull_error="fatal: boom\n"))
    monkeypatch.setattr(alerts, "post_to_slack", lambda url, message: None)
    assert code_sync.main(["--repo", str(repo), "--state-dir", str(state)]) == 1


def test_the_host_needs_only_the_standard_library():
    # The service runs the host's python3, which has no pip packages.
    scripts = Path(code_sync.__file__).resolve().parent
    allowed = set(sys.stdlib_module_names) | {"__future__", "alerts", "credentials"}
    for name in ("code_sync", "alerts", "credentials"):
        tree = ast.parse((scripts / f"{name}.py").read_text(encoding="utf-8"))
        imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        assert imported <= allowed, (name, imported - allowed)


# ---- the units startup.sh writes ----

# Review of #200, round 3 (Prit): the timer's time, the clone and the state folder are written in
# startup.sh and again in code_sync.py, so render the units as the Terraform README does and compare.
# The test service mounts startup.sh read-only for this.
@pytest.mark.skipif(sys.platform == "win32", reason="bash renders the units; CI and the compose test service run this")
def test_the_units_match_code_sync(tmp_path):
    startup = Path(__file__).resolve().parents[2] / "Deployment" / "terraform" / "startup.sh"
    script = tmp_path / "startup.sh"  # LF, so a checkout with CRLF line endings renders the same
    script.write_text(startup.read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
    units = tmp_path / "units"
    units.mkdir()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "BRT_UNITS_ONLY": "1", "BRT_SYSTEMD_DIR": str(units)}
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    timer = (units / "brt-code-sync.timer").read_text(encoding="utf-8").splitlines()
    assert f"OnCalendar=*-*-* {code_sync.TIMER}:00 America/New_York" in timer
    service = (units / "brt-code-sync.service").read_text(encoding="utf-8").splitlines()
    assert (f"ExecStart=/usr/bin/python3 -B {code_sync.REPO}/Data-Pipeline/scripts/code_sync.py "
            f"--repo {code_sync.REPO} --state-dir {code_sync.STATE_DIR}") in service
    assert f"StateDirectory={code_sync.STATE_DIR.name}" in service


# ---- the evening run's switch: the .env render and the compose wiring that carries it ----

# Review of #205 (Prit): the 18:05 schedule needs both the render's BRT_EVENING_RUN line and the compose
# file that passes it to the dag processor, which picks the schedule when it parses the DAG (#162, ADR-041).
ROOT = Path(__file__).resolve().parents[2]
# The stub fetch command of the Terraform README's "Testing the .env render".
STUB_FETCH = '#!/usr/bin/env bash\n[ -e "$STUB_DIR/$1.fail" ] && exit 1\n[ -e "$STUB_DIR/$1" ] || exit 4\ncat "$STUB_DIR/$1"\n'
# Made-up values for the five required secrets and the webhook; the other three optional slots have no version.
STUB_SECRETS = {"airflow-postgres-password": "stubpassword1", "airflow-admin-password": "stub-admin",
                "airflow-jwt-secret": "stub-jwt", "airflow-api-secret-key": "stub-api",
                "airflow-fernet-key": "A" * 43 + "=", "slack-alert-webhook": "https://example.invalid/stub-hook"}


@pytest.mark.skipif(sys.platform == "win32", reason="bash renders .env; CI and the compose test service run this")
def test_the_render_writes_the_evening_switch_once(tmp_path):
    script = tmp_path / "startup.sh"  # LF, as in test_the_units_match_code_sync
    script.write_text((ROOT / "Deployment" / "terraform" / "startup.sh").read_text(encoding="utf-8").replace("\r\n", "\n"),
                      encoding="utf-8")
    stub = tmp_path / "stub_fetch.sh"
    stub.write_text(STUB_FETCH, encoding="utf-8")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    for name, value in STUB_SECRETS.items():
        (secrets / name).write_text(value, encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "STUB_DIR": str(secrets), "BRT_RENDER_ONLY": "1",
           "BRT_ENV_FILE": str(repo / ".env"), "BRT_ENV_OWNER": f"{os.getuid()}:{os.getgid()}",
           "BRT_SECRET_FETCH_CMD": f"bash {stub}"}  # through bash, so the stub needs no exec bit
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = (repo / ".env").read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if line.startswith("BRT_EVENING_RUN")] == ["BRT_EVENING_RUN='1'"]
    assert len(lines) == 11 and "11 keys, 3 optional empty" in result.stdout
    assert not any(value in result.stdout + result.stderr for value in STUB_SECRETS.values())  # names, never values


def test_compose_passes_the_switch_and_the_contracts_to_the_scheduler_and_the_dag_processor():
    import yaml

    services = yaml.safe_load((ROOT / "docker-compose.yaml").read_text(encoding="utf-8"))["services"]
    for name in ("airflow-scheduler", "airflow-dag-processor"):
        service = services.get(name, {})  # .get throughout, so a lost key fails naming the service
        assert service.get("environment", {}).get("BRT_EVENING_RUN") == "${BRT_EVENING_RUN:-0}", name
        assert "./docs/contracts:/opt/airflow/repo/docs/contracts:ro" in service.get("volumes", []), name
