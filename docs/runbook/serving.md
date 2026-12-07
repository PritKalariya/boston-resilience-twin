# Serving on Cloud Run (#161)

The model service runs as two Cloud Run services in project 2, region `us-east1`, from one image: `brt-model` (private, `/predict`) and `brt-web` (public, `/forecasts/{date}` and the map). What each route does is in [Serving/README.md](../../Serving/README.md); why it is built this way is in [ADR-037](../decisions/ADR-037-deployment-architecture.md) and [ADR-038](../decisions/ADR-038-serving-on-cloud-run.md). Commands marked "run on main at `df5a8d7` on 2026-11-26" ran after the services were applied and deployed, with the ids given; commands marked "run on main at `669a012` on 2026-11-30" are read-only and ran on that day, at the tip of main (the `d7-docs` branch adds only documentation to it); commands marked "run on main at `5158723` on 2026-12-03" ran with main at that commit on that day, and the marker means only that. [#204's post-merge evidence comment](https://github.com/PritKalariya/boston-resilience-twin/pull/204#issuecomment-7392609836) is the source of its parts 1, 6, 7 and 8 only; every other command with this marker names its own source where it appears. The `gcloud` commands need a login with read access to project 2.

## Access

- **Who deploys:** a person in `project_admins`, who holds `roles/editor`, `roles/resourcemanager.projectIamAdmin`, `roles/run.admin` and `roles/iam.serviceAccountAdmin` in project 2 (ADR-030, ADR-036), or `ci-writer` through the `Deploy serving` workflow. A person also needs Docker and Application Default Credentials (`gcloud auth application-default login`, human only).
- **What `ci-writer` holds for a deploy.** It is usable from `main` only (ADR-030). Every grant a deploy uses, with the file that makes it (all in `Deployment/terraform-project2/iam.tf`, project 2):

  | Grant | Used by | From |
  |---|---|---|
  | `roles/run.developer` on project 2 (`ci_writer_run_developer`, lines 112-118) | pointing both services at the new image | ADR-038 decision 4 |
  | `roles/iam.serviceAccountUser` on `brt-serving` only (`ci_writer_act_as_serving`, lines 122-126), so it can deploy a revision that runs as `brt-serving` and nothing else | the same step | ADR-038 decision 4 |
  | `roles/artifactregistry.writer` on `brt-images` only (`ci_writer_images`, lines 30-36) | the image push | ADR-030 |
  | the custom role `modelRegistrar` (`ci_writer_registrar`, lines 7-27) | resolving the `production` alias to a version | ADR-030 |
  | `roles/storage.objectViewer` on the model bucket (`ci_writer_models_read`, lines 66-70) | downloading the version's files | ADR-030 |

  A deploy that fails at `deploy` or at `push` for a permission points at the first two or at the third; one that fails at `resolve` or `download` points at the last two. Project 1 has no grant a deploy uses: `ci-writer`'s read of the data bucket there (`Deployment/terraform/iam.tf`) is for the DVC remote.
- **Who can call `brt-model`.** Run on main at `669a012` on 2026-11-30:

  ```bash
  for s in brt-model brt-web; do gcloud run services get-iam-policy $s --project=boston-resilience-twin-p2 --region=us-east1; done
  ```

  `brt-model` has one binding: `roles/run.invoker` for `serviceAccount:airflow-vm-sa@boston-resilience-twin.iam.gserviceaccount.com`, the Airflow VM's account in project 1. `brt-web` has one binding: `roles/run.invoker` for `allUsers`. A project admin reaches `brt-model` through `roles/run.admin`, which the service's policy does not list. Run on the same day:

  ```bash
  gcloud projects get-iam-policy boston-resilience-twin-p2 --flatten=bindings --filter='bindings.role:(roles/run.admin OR roles/run.developer)' --format='table(bindings.role,bindings.members.flatten())'
  gcloud iam service-accounts get-iam-policy brt-serving@boston-resilience-twin-p2.iam.gserviceaccount.com --format='yaml(bindings)'
  ```

  The first lists `roles/run.admin` for one `user:` and `roles/run.developer` for `ci-writer`. The second lists `roles/iam.serviceAccountUser` for `ci-writer` and nobody else.

## Deploy only from main

`Serving/scripts/deploy.py` stops at its first step, before any registry call, unless the tree is what a reviewed commit holds. It checks two things:

1. **A clean tree** under what the image copies: `Serving`, `docs/contracts/schemas`, `Frontend` and `Model-Development/requirements.lock` (`git status --porcelain`).
2. **The tip of `origin/main`.** It runs `git fetch origin main` and then requires `HEAD` to equal `FETCH_HEAD`. A failed fetch, or a tip it cannot read, is a refusal too. It is an equality check, not "is an ancestor": an ancestor check would let a stale `main` through and needs history that the workflow's shallow checkout does not have.

Why: the first 12 characters of `HEAD` go into the image's tag and the revisions' `git-commit` label, and they must name code that was reviewed and merged. A feature branch or a stale checkout would put other code in an image whose tag and label look like `main`'s.

A refusal exits 2 with one line, `deploy failed at step tree: <message>`. The code has six, quoted here exactly from `Serving/scripts/deploy.py`:

| Line | Message |
|---|---|
| 292 | `cannot read the git commit (is this a git checkout?)` |
| 318 | `git status failed` |
| 444 | `uncommitted changes under Serving, docs/contracts/schemas, Frontend, Model-Development/requirements.lock; the image must come from a commit:`, followed by the changed paths |
| 305, raised at 451 | `cannot fetch origin main (<git's first line>); deploy from an up-to-date main checkout` |
| 309, raised at 451 | `cannot read the tip of origin main after the fetch; deploy from an up-to-date main checkout` |
| 311, raised at 451 | `HEAD <12 hex> is not the tip of origin main <12 hex>; deploy from an up-to-date main checkout` |

With `--dry-run`, the last four (the tree's content and the tip of main) only print `warning: ... (a real deploy stops here)` and the dry run goes on. The first two, which cannot read the commit or run `git status`, stop it too, because there is nothing to compare. For the first two, run from a git checkout whose `git` works. For the other four the fix is always the same: check out the current `main`, with nothing changed, and run again.

## Deploy

**By a person**, on an up-to-date `main` checkout, from the repo root. Run on main at `df5a8d7` on 2026-11-26:

```bash
python3 -m venv ~/brt-deploy-venv && ~/brt-deploy-venv/bin/pip install -q -r Serving/requirements-deploy.txt -c Model-Development/requirements.lock
~/brt-deploy-venv/bin/python Serving/scripts/deploy.py --keep ~/brt-prod-model
```

The script resolves the registry's `production` alias to a version (`--version <id>` deploys another one), downloads every file the version's `metadata.json` lists, checks every sha256, builds the image for `linux/amd64` with the model as the `model` build context, pushes it, reads the digest and points both services at it. It ends with one line per service: the URL, the revision, the model version and the image by digest. It stops without deploying at the first failure and prints `deploy failed at step <step>: <reason>` (steps: `settings`, `tree`, `credentials`, `resolve`, `download`, `verify`, `build`, `push`, `deploy`), exit code 2. A revision that fails its startup probe makes the deploy fail with the revision's condition message, and the traffic stays on the previous revision (ADR-038, decision 7).

That run resolved `production` to version 1 (MLflow run `148f88ce519341f4b8570db162e4877b`, commit `df5a8d7b814e`) and verified all five files. It pushed `brt-serving:v1-df5a8d7b814e`, digest `sha256:c54f3a696b1f4eb541628f2e71d7028416bf8171fdcc7852a4ca867cdd6ea51a`, and the new revisions were `brt-model-00002-5pm` and `brt-web-00002-qk7`.

**Through the workflow.** The `Deploy` workflow (`.github/workflows/deploy.yml`) has three triggers: a push to `main` that changes `Serving/` or `Frontend/`, `workflow_dispatch` by hand, and `model.yml`, which dispatches it after Set champion. Its job runs only when the ref is `main`; a dispatch from another ref fails at once in the `not-main` job. To run it by hand, open the Actions tab, pick `Deploy`, run it on `main`, and leave `version` empty for the production alias or give a version id. It authenticates as `ci-writer` through Workload Identity Federation (no key), installs the deploy packages, and then:

1. deploys both services with no traffic, the new revisions tagged `candidate` (`deploy.py --no-traffic --tag candidate`);
2. scores the fixture request in the version's own training image (`rollout.py expected`);
3. smoke tests the two candidate URLs (`rollout.py smoke`);
4. moves both services to 100 percent on the candidates only if the smoke test passed (`rollout.py promote`);
5. on any failure after the install, runs `rollout.py abort`, which leaves the traffic and puts `production` back on the version that serves;
6. always writes the job summary, one `brt-deploy` entry in Cloud Logging and a Slack message.

Two deploys never overlap: a second waits for the first. Why it is built this way: [ADR-042](../decisions/ADR-042-rollout-safety.md).

The first run, run `45904597092` (event `workflow_dispatch`, branch `main`, commit `df5a8d7`), succeeded in 2m14s, run on main at `df5a8d7` on 2026-11-26. Its revisions were `brt-model-00003-w8z` and `brt-web-00003-pml`, digest `sha256:98057634ba8903b1dc52c5de521a2be5082486a75fd545d9011fa943cfe4a9a2`. The digest differs from the laptop build's only because the layers' timestamps differ: the base, the packages and the model are the same.

The three triggers, each run on main at `5158723` on 2026-12-03 ([#204's evidence comment](https://github.com/PritKalariya/boston-resilience-twin/pull/204#issuecomment-7392609836), §1 and §8):

- **Push:** the merge of #204 started run `47200042944`. It failed its smoke test with a 401, because the Terraform apply came after the merge. Promote was skipped, abort ran, and `brt-model` stayed on the revision it served before. As of 2026-12-03, no push-started run had passed.
- **By hand:** run `47201639272` (`workflow_dispatch`) passed, and so did run `47204015366` (`workflow_dispatch` with a version, over an existing champion). The second moved both services and the alias to the version it was given; that version's `model.joblib` had the same sha256 as the serving one's, so it proves the path, not a change of model.
- **After Set champion:** `model.yml` run `47200042936` ran "Dispatch the deploy of a new champion". The gates said `keep_champion`, so there was no `champion.json` and it dispatched nothing. As of 2026-12-03, a dispatch after a real Set champion had not run live.

## Check a deploy

After a deploy, from the repo root:

1. **The revisions.** Run on main at `669a012` on 2026-11-30:

   ```bash
   for s in brt-model brt-web; do gcloud run revisions list --service=$s --project=boston-resilience-twin-p2 --region=us-east1; done
   for s in brt-model brt-web; do gcloud run revisions list --service=$s --project=boston-resilience-twin-p2 --region=us-east1 --format='value(metadata.name,metadata.labels.model-version,metadata.labels.git-commit)'; done
   ```

   The first prints each service's revisions with `ACTIVE` `yes` on the one taking traffic and who deployed it (a person's login, or `ci-writer`). The second prints each revision with its `model-version` and `git-commit` labels. The two revisions Terraform made from the placeholder have no labels. After run `45904597092` the newest revision of each service read `1` and `df5a8d7b814e`.

2. **The checks.** `M` and `W` are the service URLs. The first three `curl` commands ran on main at `df5a8d7` on 2026-11-26, with `M` and `W` holding the URLs the two `gcloud run services describe` lines print. The describe lines ran on main at `669a012` on 2026-11-30 and printed the same URLs:

   ```bash
   M=$(gcloud run services describe brt-model --project=boston-resilience-twin-p2 --region=us-east1 --format='value(status.url)')
   W=$(gcloud run services describe brt-web --project=boston-resilience-twin-p2 --region=us-east1 --format='value(status.url)')
   curl -s -o /dev/null -w 'model, no token: %{http_code}\n' $M/health; curl -s -w '  web: %{http_code}\n' $W/health
   curl -s -w '  model, with token: %{http_code}\n' -H "Authorization: Bearer $(gcloud auth print-identity-token)" $M/health
   curl -s -w ' web forecast 1999-01-01: %{http_code}\n' $W/forecasts/1999-01-01
   curl -s -w ' web brief 1999-01-01: %{http_code}\n' $W/briefs/1999-01-01
   curl -s -o /dev/null -w 'web history: %{http_code}\n' $W/history
   ```

   The forecast line (the last) ran on main at `669a012` on 2026-11-30, run by a person, and printed `{"detail":"no forecast for 1999-01-01"} web forecast 1999-01-01: 404`. It replaces the earlier form that sent the body to `/dev/null`, so that the detail prints. Expected, and what each result is for:

   - `model, no token: 403`: Cloud Run refuses an unauthenticated call before any of our code runs.
   - `web: 200` with `{"status":"ok"}`: the public service is up.
   - `model, with token: 200` with `"model_version":"1"` and the run id `148f88ce519341f4b8570db162e4877b` (after the deploys above): the model passed its hash and threshold checks. A 503 with a `reason` means it failed one; that revision never becomes ready, so look for `model_not_loaded` in the logs (below).
   - `{"detail":"no forecast for 1999-01-01"} web forecast 1999-01-01: 404`: the detail, then the status. `brt-serving` can read `forecasts/` and there is no file for that date (`forecasts.py` maps the bucket's 404 to "no forecast"). That is the healthy answer.
   - A 502 whose detail ends `failed with status 403` (`reading gs://... failed with status 403`): the bucket refused the read, so the project 1 grant is missing (`serving_forecasts_reader` in `Deployment/terraform/iam.tf`; apply project 2 first, then project 1). `forecasts.py` turns every bucket answer other than 200 and 404 into a 502, so a missing grant is a 502 here, never a 403.
   - Any other 502, with a detail of `reading gs://... failed with status <other>`, `cannot read gs://...: <error type>` or `cannot read forecasts: <error type>`: the bucket or its credentials could not be reached, or the bucket answered something else. The detail names which; the failed request shows in the `brt-web` log query below.
   - `{"detail":"no brief for 1999-01-01"} web brief 1999-01-01: 404`: the brief route is deployed (#239) and finds no brief for that date, the healthy answer. A 404 with `{"detail":"Not Found"}` means the revision serving predates the route.
   - `web history: 200` once an evening run has written `forecasts/history.json` (#239). Before the first one it is a 404 with `{"detail":"no history file yet: the evening run writes it"}`. The 500 and 502 answers of both routes read as the forecast's above.
   - A 403 from `brt-web` itself: Cloud Run refused the call before our code ran, so the `allUsers` `roles/run.invoker` binding on `brt-web` is gone. Read the policy in "Access".

3. **Parity with the training code.** The deployed service must return the probabilities that the training image gives for the same model, to within 1e-9. It needs `~/brt-prod-model` from the deploy (`--keep`), the training image `brt-train:local` ([Model Development README](../../Model-Development/README.md#run-it-without-our-cloud)) and `features.parquet`, which `parity.py` reads for the Arrow types of the inputs. Run on main at `df5a8d7` on 2026-11-26, with `M` set as above:

   ```bash
   P=(docker run --rm --network host -v "$PWD/Serving/scripts:/parity:ro" -v "$PWD/docs/contracts/fixtures/predict:/request:ro" -v "$PWD/Serving/tests/data:/nulls:ro" -v "$HOME/brt-prod-model:/model:ro" -v "$PWD/Data-Pipeline/data/processed/features.parquet:/features.parquet:ro" brt-train:local python /parity/parity.py --model-dir /model --url "$M")
   "${P[@]}" --request /request/request.json --token "$(gcloud auth print-identity-token)" | tail -2
   "${P[@]}" --request /nulls/request_nulls.json --token "$(gcloud auth print-identity-token)" | tail -2
   ```

   Each ends `max absolute difference 0 over 24 units (tolerance 1e-09): PASS` (exit 0; a difference above 1e-09 prints `FAIL` and exits 1). The first request is the contract's fixture, the second has nulls in the inputs that may be null. Both passed against the laptop deploy's `brt-model-00002-5pm`. The fixture request was run again against `brt-model-00003-w8z`, the workflow's revision, and passed.

4. **No drift from Terraform.** Run on main at `669a012` on 2026-11-30, and on main at `df5a8d7` on 2026-11-26 after the first deploy:

   ```bash
   terraform -chdir=Deployment/terraform-project2 plan -no-color | grep -E 'No changes|Plan:'
   ```

   It prints `No changes. Your infrastructure matches the configuration.` A `Plan:` line means Terraform and the project differ. After a deploy the usual cause is a field the deploy changed that `ignore_changes` does not list ("Change the infrastructure" below).

## Roll back

After every rollout, pass or fail, the registry's `production` alias equals the `model-version` label of the `brt-model` revision that holds 100 percent of its traffic (ADR-042, decision 1). `promote`, `abort` and `rollback` each finish by enforcing it, so use them and do not move the alias or the traffic by hand: nothing watches the rule between rollouts. The commands in this section run from the repo root, with the venv from "Deploy" (`~/brt-deploy-venv/bin/python` in place of `python`) and Application Default Credentials (`gcloud auth application-default login`, human only), by a person in `project_admins` ("Access"). `rollout.py smoke` needs more than ADC: a gcloud user login (`gcloud auth login`) or `BRT_ID_TOKEN` set, because its ID token comes from `BRT_ID_TOKEN` or `gcloud auth print-identity-token`. With ADC alone it stops at `rollout failed at step token`.

- **A bad model that was promoted.** Use `rollout.py rollback` ("Roll back a rollout" below). It moves traffic and the alias together, which `registry.py rollback` alone would not: Cloud Run would keep serving the bad revision.
- **A rollout that failed.** The traffic did not move. See "What a failed run leaves" below, and run `rollout.py abort` if the report's Registry line says to.
- **Bad serving code.** Revert the change on `main` through a reviewed pull request, then run "Deploy" above from the new tip of `main`.

### Roll back a rollout

Run on main at `5158723` on 2026-12-03, after a rollout of another version had moved the traffic and the alias (#204's evidence comment, §7):

```bash
python Serving/scripts/rollout.py rollback
```

Each service goes back to the revision that served before the current one, read from the `previous-revision` label of the `brt-model` revision that serves now; `brt-web` goes to its newest revision with the same `model-version` and `git-commit` labels as that `brt-model` target. `brt-model` moves first. Then `production` goes to that version. It prints one `rolled back <service>: <from revision> -> <to revision>` line per service and ends `production is version <version> (was <version>)`; in that run it went from the revisions of the rolled-out version back to the earlier version's, and ended `production is version 1 (was 18)`.

To go back to a revision that is not the previous one, name it. Run by hand on main at `5158723` on 2026-12-03, after Deploy run `47215790725` (`workflow_dispatch`, version 18) had put version 18 on top of that revision:

```bash
python Serving/scripts/rollout.py rollback --to-revision brt-model-v1-5158723-1796331590
```

It printed:

```
rolled back brt-model: brt-model-v18-5158723-1796336337 -> brt-model-v1-5158723-1796331590
rolled back brt-web: brt-web-v18-5158723-1796336337 -> brt-web-v1-5158723-1796331590
production is version 1 (was 18)
```

Change the revision to the `brt-model` revision to go back to (the first column of the revisions list in "Check a deploy"); `brt-web` follows by its labels.

The command goes back one step at a time along the `previous-revision` labels and never forward. It stops with exit code 2 and one line naming the step, and moves nothing, if the serving revision has no `previous-revision` label (the first rollout from the Terraform placeholder, or a revision that was not made by a no-traffic deploy) or if the revision it names was deleted: use `--to-revision` then. If the second service cannot be moved it puts the first back; if it cannot put one back it names that service and says to run `rollback --to-revision`.

### Check what serves and where production points

Run by hand on main at `5158723` on 2026-12-03, after the `rollback --to-revision` run above:

```bash
python Model-Development/scripts/registry.py status
gcloud run services describe brt-model --region us-east1 --project boston-resilience-twin-p2 --format='yaml(status.traffic)'
```

The first prints one line per registry version, newest first: the version, its aliases (`-` for none), the model type, the first 12 characters of the data version and of the commit, the gates decision (`promote` or `keep_champion`) and the creation time. The version with `production` is the one the registry names. After the `rollback --to-revision` run above, on 2026-12-03, it printed version 18 with the alias `candidate` and gates `keep_champion`, and version 1 with `default,production` and gates `promote`. The registry alias `candidate` is set by `registry.py push` on the version it registers, a challenger that has not been promoted; it has nothing to do with the Cloud Run tag `candidate`, which `deploy.py --tag candidate` puts on a revision. The second prints `brt-model`'s traffic list: the revision at 100 percent is what serves, and a revision with the tag `candidate` at 0 percent is a deployed candidate that serves nothing. To read the serving revision's `model-version` label, use the revisions list in "Check a deploy". The two must agree; if they do not, see "What a failed run leaves".

### A failing rollout by hand

This rehearses what `deploy.yml` does when a candidate fails its smoke test: the alias is on a version that is not serving, a candidate is deployed with no traffic, the smoke test fails on a 1 ms p95 limit, and `abort` puts the alias back. It moves the alias and adds a revision at 0 percent, never traffic. It needs a clean checkout of the tip of `main` (`deploy.py` refuses otherwise, "Deploy only from main"), and Docker for steps 2 and 3. Run by hand on main at `5158723` on 2026-12-03, in this order. [#204's evidence comment](https://github.com/PritKalariya/boston-resilience-twin/pull/204#issuecomment-7392609836), §6, gives the steps and what they printed; the commands below are the full ones as run, since the comment leaves out `rollout.py expected` and `--expected`:

```bash
python Model-Development/scripts/registry.py rollback --to <version>
python Serving/scripts/deploy.py --version <version> --no-traffic --tag candidate --keep /tmp/m<version>
python Serving/scripts/rollout.py expected --model-dir /tmp/m<version> --out /tmp/exp<version>.json
python Serving/scripts/rollout.py smoke --expected /tmp/exp<version>.json --out /tmp/smoke<version>.json --p95-limit-ms 1
python Serving/scripts/rollout.py abort
```

Change `<version>` to a registry version that is not the one serving. The 2026-12-03 run used version 18 while `production` served version 1; the `/tmp` names are scratch paths.

1. **Put the alias on that version.** This is the state Set champion leaves after a promotion: the registry names a model that Cloud Run is not serving.
2. **Deploy it with no traffic.** Each service gets one PATCH that adds a revision at 0 percent with the tag `candidate` and keeps all traffic on what serves now. `--keep` writes the model files that step 3 reads.
3. **Score the fixture.** The version's own training image, run with no network, writes the expected probabilities to the `--out` file.
4. **Smoke test with a limit that cannot pass.** The checks run in order and stop at the first failure. In the run, `/health` and the fixture request to `/predict` passed, then the p95 check failed with `warm_p95: FAIL: warm p95 <ms> ms over 20 calls, limit 1.0 ms`. The command exits 1 and writes the `--out` file with `passed` false, which `promote` would refuse. This step needs a gcloud user login (`gcloud auth login`) or `BRT_ID_TOKEN` set, not ADC alone: `rollout.py` takes its ID token from `BRT_ID_TOKEN`, else from `gcloud auth print-identity-token`, and with ADC alone it stops at `rollout failed at step token`.
5. **Abort.** It leaves the traffic and moves `production` back to the version that serves. It printed `traffic untouched; production moved back to version <version>` (the full line starts `abort:` and ends with the serving `brt-model` revision).

After it, the two commands in "Check what serves and where production points" show `brt-model` at 100 percent on the revision that served before step 2, and `production` on that version. In the run, on 2026-12-03, `gcloud run services describe brt-model` showed `brt-model-v1-5158723-1796331590` at 100 percent and `brt-model-v18-5158723-1796332575` at 0 percent with the tag `candidate`, and `production` was back on version 1.

### What a failed run leaves

- **The traffic is where it was.** A smoke test, a deploy or an expected-score step that fails never moves traffic. A failed `promote` puts back any service it already moved.
- **The `candidate` tag stays on the failed revision at 0 percent until the next deploy.** The tag is the fixed string `candidate`, so each service's candidate URL stays the same; the next deploy with `--tag candidate` moves it to the new revision, and a promote takes it off the revision that now serves. A failed revision is not deleted. Observed on `brt-model` after the abort in "A failing rollout by hand", on 2026-12-03: `gcloud run services describe brt-model` showed the serving revision `brt-model-v1-5158723-1796331590` at 100 percent and the failed `brt-model-v18-5158723-1796332575` at 0 percent with the tag `candidate`. A real failed run: push run `47200042944` (2026-12-03) failed its smoke test with a 401, because the Terraform apply came after the merge; promote was skipped, abort ran, and `brt-model` stayed on the revision it served before. A merge that changes both Terraform and `Serving/` starts the push run before the apply; after the apply, dispatch `Deploy` by hand on `main`, as run `47201639272` did.
- **The registry may disagree with Cloud Run.** Set champion moves `production` before the deploy, so a failed deploy leaves it on a version that is not serving until `abort` runs. A failed run's report says which case it is in its **Registry** line (the job summary's Registry row, the `Registry:` line of the Slack message and the `registry` field of the log entry):
  - `the registry is consistent: production is on version <n>, which is what brt-model serves`: nothing to do.
  - `the registry and serving disagree: production is on <version> but brt-model serves <version>: run python Serving/scripts/rollout.py abort`: run abort.
  - `the alias could not be read: run python Serving/scripts/rollout.py abort once access works`: run abort once you have access.

  The workflow runs abort itself after a failure in any step after the install (a failure of the authentication, Python or install step skips it), so after such a failure a line that tells you to run it means the abort step failed too (the report then says "the abort step failed too") or could not read the registry. The command is the one in "A failing rollout by hand", step 5:

  ```bash
  python Serving/scripts/rollout.py abort
  ```

  If the serving revision's `model-version` label is missing or `0` (the Terraform placeholder, or a local model that is not registered), abort leaves the alias alone, prints the disagreement and exits 2: there is nothing to set it to.
- **A line that says `traffic MOVED`** in the Traffic row means a candidate serves after the failure. Run `python Serving/scripts/rollout.py rollback` ("Roll back a rollout").
- **A deploy lost to a moving `main`.** If `main` moves while a run waits, its commit is no longer the tip, `deploy.py` refuses and abort undoes the promotion in the registry. Dispatch `Deploy` again on `main` with the `version`.

## Read the logs

Both services write JSON lines to stdout, which Cloud Run sends to Cloud Logging in project 2. Read them with `gcloud logging read`. Run on main at `669a012` on 2026-11-30:

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="brt-model" AND jsonPayload.event="predict"' --project=boston-resilience-twin-p2 --freshness=7d --limit=3 --format='value(timestamp,resource.labels.revision_name,jsonPayload)'
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="brt-web" AND httpRequest.status>=400' --project=boston-resilience-twin-p2 --freshness=7d --limit=4 --format='value(timestamp,httpRequest.requestMethod,httpRequest.requestUrl,httpRequest.status)'
```

The first prints one line per `/predict` call: the time, the revision and `event=predict;latency_ms=...;model_version=1;rows=24;status=200`. The second prints each `brt-web` request that failed, such as the `404` for `/forecasts/1999-01-01` in the checks. To see why a revision's model did not load, replace the `predict` filter with `jsonPayload.event="model_not_loaded"` and print `jsonPayload.reason`; it prints nothing when every revision loaded its model (`model_loaded` is the other event). `--freshness` and `--limit` bound the output; raise them to look further back.

### The rollout log entry

Every rollout writes one entry to the `brt-deploy` log in project 2: `INFO` on a pass, `ERROR` on a fail, with the outcome, the version, both revisions, the commit and, on a fail, the failed check. Run on main on 2026-12-03:

```bash
gcloud logging read 'logName="projects/boston-resilience-twin-p2/logs/brt-deploy"' --project boston-resilience-twin-p2 --limit 2 --format='value(timestamp,severity,jsonPayload.outcome,jsonPayload.version,jsonPayload.revisions)'
```

It prints one line per entry, newest first: the time, the severity, the outcome, the version and the revisions. The entry it read for run `47201639272` has the timestamp `2026-12-03T21:02:24Z`. A rollout with no entry means the logging step failed or was skipped (it is a warning, not a failure, in the workflow).

## Change the infrastructure

Terraform creates the two services with a public placeholder image and owns everything about them except what a deploy changes:

- **Terraform owns** (`Deployment/terraform-project2/cloud_run.tf` and `iam.tf`): the environment (`SERVING_ROUTES`, and `FORECASTS_ROOT` on `brt-web`), the scaling limits, the CPU and memory, the startup probe, the runtime account `brt-serving`, the custom audiences the smoke test's token uses, and the invoker bindings. It also sets each service's first traffic (latest revision, 100 percent), but `traffic` is in `ignore_changes` (below), so an apply never moves it. The one project 1 piece, `brt-serving`'s read grant on `forecasts/`, is in `Deployment/terraform/iam.tf`.
- **The deploy owns exactly what `lifecycle.ignore_changes` lists:** the container image, the template labels, the revision name, the `client` and `client_version` fields the API sets, and `traffic`, which `deploy.py --no-traffic` and `rollout.py` move (ADR-042, decision 10). That is why a later apply does not roll a deployed revision back, and why the plan in "Check a deploy" prints `No changes` after one.
- **If the deploy script starts changing another field,** add it to `ignore_changes` in the same PR, or the next apply reverts it. `traffic` is already there: a split set by hand also stays until a rollout command or a person changes it.
- **The script checks its own settings.** It refuses a service whose live `SERVING_ROUTES` differs from `Serving/deploy.csv`, with a message that sends you to the plan.

To change any of this, change the `.tf` file in a reviewed PR and follow the existing steps: [Project 2 infrastructure, Apply (human only)](project-2-terraform.md#apply-human-only), and [Project 1 infrastructure, Apply](project-1-terraform.md#apply) for the bucket grant. Apply project 2 first, because the project 1 grant names an account that project 2 creates. Print the plan before every apply, and read the cost below.

## Cost

From [ADR-038](../decisions/ADR-038-serving-on-cloud-run.md) (decision 5, "Consequences" and "Where it breaks"); the numbers are its, not measured here.

- **Idle:** Cloud Run is free at idle. Both services scale to zero (minimum instances 0) and bill CPU only while a request is served. What remains is the stored images in `brt-images`, cents a month.
- **Per deploy:** one image of about 1 GB uncompressed in `brt-images`. The cleanup policy keeps the 10 newest `brt-serving` images and deletes older untagged ones after 7 days ([Cleanup policy on `brt-images`](project-2-terraform.md#cleanup-policy-on-brt-images-176)); the repository's rate is in [Cost before you apply](project-2-terraform.md#cost-before-you-apply). A deploy host or runner does the build; the evening run's `/predict` call costs cents.
- **Worst case:** a sustained flood of requests to the public `brt-web`. Its maximum is one instance, so one instance running all month is about 66 dollars at list price before the free tier, plus 40 cents per million requests it serves and egress. Nothing stops that spend except the budget alerts ([Budget alerts](project-2-terraform.md#budget-alerts)). ADR-038 "Where it breaks" names the first move.

## Not covered here

- **Teardown:** not written here; ADR-038 "Consequences" names the resources a teardown removes.
