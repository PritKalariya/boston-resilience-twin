# ADR-042: Rollout safety: a deploy gets no traffic until it passes a smoke test, the registry alias follows what serves, and a rollback is one command

- Status: proposed
- Date: 2026-12-01
- Owner: PritKalariya
- Phase: deploy
- Amends ADR-038 decision 6 (`traffic` joins `ignore_changes`, as that decision required before any rollout) and decision 7 (the workflow is `deploy.yml`, runs on a push to main and on dispatch, and an automatic deploy now exists). ADR-038's status line points here, the rename is a dated note under its decision 7, and its original text is unchanged.
- Corrects ADR-038 decision 1 and the `airflow_vm_sa_email` variable description: `airflow-vm-sa` is the only identity that holds `roles/run.invoker` on `brt-model`, but `ci-writer` can invoke it too, through `run.routes.invoke` in the project-level `roles/run.developer` it already holds (decision 3).
- Amends ADR-030 (the roles of `ci-writer`): it gains `roles/logging.logWriter` in project 2 (decision 9).
- Does not amend ADR-035: the registry CLI runs on the runner, not in the training image, and the one step that runs the training image mounts no credentials (decision 7).

## Context

ADR-037 decision 1 promised that a promotion deploys a revision with no traffic, smoke-tests it and moves the traffic, and that a rollback is a traffic move. ADR-038 built the deploy (a script that puts an image on both services, with `traffic` left to Terraform at latest revision, 100 percent) and said D12 must add `traffic` to `ignore_changes` before it splits traffic. Until now a deploy sent all traffic to the new revision the moment it was ready, by hand, with nothing between a bad model and the evening run.

Three facts shape what follows.

- `model.yml` moves the registry's `production` alias in its Set champion step, before any deploy exists. So between that step and the end of the deploy the registry names a model that Cloud Run is not yet serving.
- `brt-model` is not public. A smoke test must call a URL that does not exist before the deploy (the tagged candidate URL) with a token whose audience Cloud Run accepts for it.
- `ci-writer` is usable from `refs/heads/main` only (ADR-030), so none of this can run on a pull request. The tests hold its shape; the first real run is after the merge.

## Decision

### 1. The invariant

After every rollout, pass or fail, the registry's `production` alias equals the `model-version` label of the `brt-model` revision that holds 100 percent of its traffic. Promote, abort and rollback each end by enforcing it through one function (`Rollout.enforce_invariant`), which reads the serving revision's label and the alias and moves the alias with the registry CLI when they differ. A serving revision whose label is missing or `0` (a local model that is not registered, ADR-038 decision 8) leaves the alias alone, prints the disagreement and exits 2: there is nothing to set it to.

- Chosen against: checking the alias only at the end of a pass, and trusting the failure path to have left it right.
- Why: the failure path is where Set champion has already moved the alias, so it is the path that breaks the rule.
- Breaks when: a person sets the alias or the traffic by hand outside these commands. The next rollout restores the rule; nothing watches it between rollouts.

### 2. Deploy with no traffic, a fixed tag, and a record of what served before

`deploy.py` gains `--no-traffic` and `--tag`. With `--no-traffic` the one PATCH that makes the new revision also pins 100 percent to the revision serving now and gives the new revision a 0 percent target with the tag. The revision name is chosen before the PATCH (`<service>-v<version>-<commit7>-<epoch seconds>`), so the same call can name it, and there is no moment at which the new revision serves. The tag is the fixed string `candidate`: it moves to the new revision on every deploy, so each service's candidate URL never changes. The new revision's template carries `previous-revision`, the revision that served when it was deployed, which is what a rollback follows. `--tag` needs `--no-traffic`. Without the flags deploy.py is unchanged.

- Chosen against: two PATCHes (pin, then deploy), and `gcloud run deploy --no-traffic`.
- Why: two calls leave a window; deploy.py already uses the Admin API (ADR-038 decision 6) and a fixed tag needs the traffic list.
- Breaks when: two deploys run in the same second (the revision name repeats and Cloud Run refuses it with a 409; the concurrency group makes this a rerun, not a race).

### 3. Custom audiences, so CI can hold its token before the deploy

`cloud_run.tf` gives each service one fixed custom audience (`brt-model-rollout`, `brt-web-rollout`). The auth step of `deploy.yml` asks for an ID token for `brt-model-rollout` (`token_format: id_token`) before the deploy and the smoke step presents it on the tagged URL. Google's documentation states that the default URL stays an accepted audience beside custom ones, so `airflow-vm-sa`'s calls are unchanged; deploy.py's PATCH names `template` and `traffic` fields only, never `custom_audiences`, which Terraform owns. `brt-web` is public, so its candidate gets no token. `ci-writer` can call `brt-model` because `roles/run.developer` holds `run.routes.invoke` and `run.services.update` (checked with `gcloud iam roles describe`); `roles/iam.workloadIdentityUser` holds `iam.serviceAccounts.getOpenIdToken`, which the ID token needs. By hand, `rollout.py smoke` takes the token from `BRT_ID_TOKEN`, else from `gcloud auth print-identity-token`.

- Chosen against: a grant of `run.invoker` to `ci-writer` (a second binding for something it already can do) and a smoke test run from the VM (the VM may be stopped, ADR-029).
- Breaks when: the audience in Terraform and the one in `deploy.yml` differ (a test compares them in a checkout), or Google stops accepting the default audience beside custom ones.

### 4. Expected probabilities come from the version's own training image

A step runs the training image recorded in the version's `metadata.json` (`training_image_digest`) with `--network none` and `--read-only`. It mounts the verified `model.joblib` that `deploy.py --keep` wrote, the fixture request, the request schema and `Serving/scripts/expected_scores.py` read-only, and a folder for the answer. The script builds one frame with the dtypes the request schema gives (integer inputs int64, the rest float64, null as NaN) and writes `predict_proba`'s column 1 unrounded: the call `step_reload_check.py` makes, on the libraries the model was trained with. It writes `expected.json` and nothing under `Model-Development/`. No credential is mounted: the pull uses the runner's own login, the run has no network.

- Checked on 2026-12-01: version 1's training image scored the fixture identically to the live `brt-model` (24 rows, maximum absolute difference 0.0).
- Chosen against: a committed expected file (stale at every new model), the service's own answers as the reference (cannot catch a wrong model), and scoring in the Serving image (shares the code under test).
- Why: the Serving image pins numpy, pandas, scikit-learn and lightgbm to `Model-Development/requirements.lock` (checked for #166, all four equal), so the two images agree to 1e-9 as long as that holds. The reference is independent of the service's frame builder.
- Breaks when: a version has no `training_image_digest` (an early or local push): the step fails and that version cannot be deployed by this workflow. Or the Serving pins and the lock drift: `test_lock.py` fails first.

### 5. The smoke test and the p95 rule

`rollout.py smoke` runs four checks in order and stops at the first failure: `/health` on `brt-model`'s candidate; the fixture request to `/predict` with every probability within 1e-9 of `expected.json`, in the expected unit order, and `model_version` equal to the candidate revision's label; twenty more `/predict` calls whose p95 is at most `--p95-limit-ms` (default 1000); `/health` on `brt-web`'s candidate. The p95 is the nearest rank: the 19th of 20 sorted times, so one slow call in twenty does not fail it and two do. The first `/predict` is timed and recorded, not gated. It writes `smoke.json` with every check's result. The first call is the first call after the deploy, not a guaranteed cold start: Cloud Run starts an instance for the startup probe, and the first `/predict` may land on it. The job summary labels the number "First /predict after the deploy", and `smoke.json` keeps it under `cold_start_ms`.

- Chosen against: gating the first call (ADR-038 decision 5 accepts a cold start) and a p99 (20 calls cannot show it).
- Breaks when: the limit is wrong for the service. 1000 ms is a first value, not a calibrated one; it is a flag and a workflow edit to change.

### 6. Promote, abort and rollback

- `promote --smoke smoke.json` moves both services to 100 percent on their candidate, `brt-model` first, and only on the record of a passing smoke test of those candidates. Before any move it refuses (exit 2, traffic and alias untouched) unless the file reads, `passed` is exactly true, and `revisions` equal the revisions tagged `candidate` on both services now, so a record of an earlier deploy cannot promote a later one. If the second move fails it reads what each service serves and puts every service back, then enforces the invariant on what is there, then exits non-zero. If it cannot put one back it says which and names the rollback command. The tag leaves a revision that now serves.
- `abort` leaves traffic untouched and enforces the invariant: the alias goes back to the version serving. If that version is 0 or missing it leaves the alias, reports the disagreement and exits non-zero. A failed rollout therefore un-promotes the champion in the registry: Set champion's move is undone, and `previous` and `production` name the same version until the next promotion (ADR-006 step 5).
- `rollback [--to-revision R]` is the one documented command, from the repository root with the deploy requirements installed and application default credentials: `python Serving/scripts/rollout.py rollback`. By default each service goes back to the revision that served before the current one, read from the `previous-revision` label of `brt-model`'s serving revision. With `--to-revision R`, `R` is a `brt-model` revision. `brt-web` follows by pairing: its newest revision with the same `model-version` and `git-commit` labels as the `brt-model` target. Then the alias goes to that version and the command prints what moved. Moves happen `brt-model` then `brt-web`, with the same put-back as promote.
- Alias moves go through the registry CLI (`Model-Development/scripts/registry.py rollback --to <version>`), after a read that skips the call when the alias already agrees. The CLI's own check ("already holds production") is never hit.

- Chosen against: a rollback that moves only the alias (the traffic would still serve the bad model), and "previous" taken from creation order (a revision that failed its smoke test and never served would be chosen).
- Breaks when: the serving revision has no `previous-revision` label (it was not made by a no-traffic deploy, so the first rollout from the Terraform placeholder has nothing to go back to: name one with `--to-revision`), or the revision it names was deleted.

### 7. The workflow, and how the registry CLI runs in it

`deploy.yml` (renamed from `deploy-serving.yml`) runs on `workflow_dispatch` (keeping the `version` input) and on a push to main that changes `Serving/**` or `Frontend/**`. Every job is guarded to `refs/heads/main`: `deploy` runs only there, and a `not-main` job fails any other ref fast with the reason. Concurrency group `deploy`, no cancelling, for main; another ref gets a group of its own, so a refused dispatch cannot displace a queued deploy (GitHub keeps one waiting run per group). Permissions are `contents: read`, and `id-token: write` on the deploy job only. The steps are: deploy with no traffic, expected values, smoke, promote, abort on failure, report always.

The registry CLI runs on the runner, as `ci-writer`, in the same Python 3.12 environment as `deploy.py`, with `pandas` added to `Serving/requirements-deploy.txt` at the lock's version because `registry.py` imports `training_data`. No training image, no mounted credentials file: ADR-035 stands as written.

- Chosen against: running the CLI in the training image through `in_image.sh` with `MOUNT_GCP_CREDENTIALS=1`.
- Why: that would need the training image built or pulled in every deploy and an amendment to ADR-035, to run one REST call that needs pandas.
- Breaks when: `registry.py` imports something the deploy requirements lack. `rollout.py` runs it, so the first call fails loudly, and a test of the argument list keeps the CLI's interface fixed.

### 8. model.yml dispatches the deploy, and the window it leaves

After Set champion on main, a separate job downloads the run's `model-artifacts`, and only when `champion.json` exists dispatches `deploy.yml` on main with its `model_version`. That job alone holds `actions: write`. If the dispatch fails the job and so the run fails, and Slack gets the recovery command (`gh workflow run deploy.yml --ref main -f version=<version>`). The job is outside `model-ci`, so the required check is what it was. The dispatch also works with GitHub's rule that events made by `GITHUB_TOKEN` start no workflow: `workflow_dispatch` is the exception.

The failure window: from Set champion to the end of the deploy, the registry's `production` alias is the new version while Cloud Run serves the old one. A failed or missing deploy leaves that disagreement until `abort` (the deploy ran and failed) or a recovery dispatch. A dispatch that never ran leaves it in place and Slack says so.

- Chosen against: dispatching from the monitor workflow's poll (a day's delay, ADR-037 decision 5), and moving the alias only after the deploy (an edit to `Model-Development/`, which retrains on main and is not this task's to change).
- Breaks when: the dispatch is dropped by a newer queued run in the group. That run deploys the production alias, which is the same version, so the result is the same.
- Breaks when: main moves while a run waits in the concurrency group. Its commit is then no longer the tip of main, so `deploy.py` refuses, `abort` runs and the promotion in the registry is undone. The recovery is a re-dispatch: `gh workflow run deploy.yml --ref main -f version=<version>`.

### 9. Reporting on pass and on fail

Every run ends with the job summary (versions, both revisions, the commit, the first `/predict` after the deploy, warm p95, each check's result), one Cloud Logging entry (`gcloud logging write brt-deploy`, project 2, JSON with the version, both revisions, the commit, the outcome and the failed check) and a Slack message through `SLACK_ALERT_WEBHOOK`, built as `step_notify.py` builds its own (escaped, https only, an outage or an empty webhook is a warning). A pass says "new model deployed" with the version and revisions. A fail names the failed check and says whether the traffic is unchanged, reading Cloud Run to say it: if the traffic did move, it says so and names the rollback command. A failure to write the log entry is a warning, since the rollout has already ended. `ci-writer` gets `roles/logging.logWriter` at project level (the role cannot be narrowed to one log); it holds `logging.logEntries.create` and nothing that reads or deletes logs.

### 10. Terraform

`traffic` is in `ignore_changes` of both services, so an apply never moves traffic (a hand-set split also stays, until a rollout command or a person changes it). `custom_audiences` is set (decision 3). The grants are the one logWriter member (decision 9). The plan is 1 to add, 2 to change in place, 0 to destroy.

### 11. The first run is after the merge

The workflow cannot run before it is on main, `ci-writer` cannot be used elsewhere, and the push trigger fires on the merge itself (this PR changes `Serving/`). Nothing here has run against Cloud Run: the tests use a stateful fake of the registry, the bucket, the two services and their traffic, and the workflow files are checked by shape. The merge also changes `model.yml`, which `model.yml`'s own change filter counts as a model change, so a model pipeline run on main starts at the merge; if it sets a new champion it dispatches the first deploy. Terraform is applied by Prit first (custom audiences and the log grant), or the first deploy's ID token and logging step fail.

## Alternatives considered
| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| `gcloud run deploy --no-traffic` and `gcloud run services update-traffic` | None extra | Low | A tool outside the lock; the PATCH that makes and pins in one call is not available, so a window exists |
| Expected values committed to the repository | None | Low | Stale at the next model; a model change needs a second commit to deploy |
| The service's own answers as the reference | None | Low | A wrong model that answers consistently passes |
| Registry CLI in the training image with `MOUNT_GCP_CREDENTIALS=1` | A training image build or pull per deploy | Medium | Amends ADR-035 for one REST call |
| A rollback that moves only the alias | None | Low | Cloud Run keeps serving the bad revision, so the invariant is false |
| Terraform owns traffic | None | Low | Every apply moves traffic back to the latest revision |
| **This ADR** | Cloud Run cents per rollout, one 1 GB image per deploy, log entries of about 1 KB | High | Each decision's "breaks when" |

## Consequences

- Two files change meaning for the team: a merge to main that touches `Serving/` or `Frontend/` redeploys the production model (a smoke-tested build of about 1 GB, cents), and a new champion deploys itself. Both end with the traffic only moving after a pass.
- Terraform adds one resource (the `logging.logWriter` member, free) and changes two services in place (custom audiences, free). Teardown: revert this PR's commit and apply, or `terraform destroy -target=google_project_iam_member.ci_writer_log_writer` for the grant alone. The log entries are well inside Cloud Logging's free allotment.
- The tests are in `Serving/tests` (`test_rollout.py`, `test_expected_scores.py`, `test_deploy_workflow.py`) and run under component CI with no network and the 70 percent bar. They use a stateful fake and assert the invariant after every ending. The README and runbook for these commands are #185's.

## Where it breaks

- The window of decision 8: between Set champion and the end of the deploy the alias and Cloud Run disagree, and nothing but the deploy ends it.
- A failed rollout un-promotes the champion (decision 6). The next training run compares with the champion that serves, which is the right one, but the failed version stays in the registry with no alias and its `previous` bookkeeping is the same as after a rollback.
- The first rollout from the Terraform placeholder revision has no version label: a failed smoke test cannot set the alias (it exits non-zero and says so), and a rollback has no default target.
- The smoke test calls one instance, in sequence. It shows latency on a warm instance, not behavior under concurrent load, and the first call after the deploy is recorded but never fails a deploy.
- `rollback` goes back one step at a time along `previous-revision` labels and never forward. A revision whose predecessor was deleted needs `--to-revision`.
- `gcloud logging write` relies on the auth action exporting the credentials path gcloud reads (`CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE`); if it does not, the entry is a warning, not a failure, and a missing entry is the sign.
- A push that changes only a Serving test or the README still builds and deploys the alias: cents and about 1 GB in `brt-images`, which has no cleanup policy (ADR-038).
- Note (2026-12-04): `brt-images` now has a cleanup policy (#176, `Deployment/terraform-project2/artifact_registry.tf`): untagged images are deleted after 7 days, except that every `brt-train` image, tagged or not, and the 10 newest `brt-serving` images are kept. Training images and tagged serving images are never deleted, so the repository still grows with each main run and each deploy (runbook, "Cleanup policy on `brt-images` (#176)").
- Google's statement that the default audience stays valid beside a custom one is documentation, not observed here. If the VM's calls fail after the apply, remove `custom_audiences` and deploy by dispatch with a token minted another way.

## Revisit when

- The first real run, in particular decision 3's audiences, decision 4's image pull and decision 9's logging step.
- A cold start times out the evening run (ADR-038 decision 5): then the first call becomes a gate.
- A second model-service consumer, or a canary split of traffic between two revisions.
- Cloud Run starts keeping a traffic history, which would replace the `previous-revision` label.
