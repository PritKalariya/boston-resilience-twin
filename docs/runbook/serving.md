# Serving on Cloud Run (#161)

The model service runs as two Cloud Run services in project 2, region `us-east1`, from one image: `brt-model` (private, `/predict`) and `brt-web` (public, `/forecasts/{date}` and the map). What each route does is in [Serving/README.md](../../Serving/README.md); why it is built this way is in [ADR-037](../decisions/ADR-037-deployment-architecture.md) and [ADR-038](../decisions/ADR-038-serving-on-cloud-run.md). Commands marked "run on main at `df5a8d7` on 2026-11-26" ran after the services were applied and deployed, with the ids given; commands marked "run on `d7-docs` at `669a012` on 2026-11-29" are read-only and ran on that day. The `gcloud` commands need a login with read access to project 2.

## Access

- **Who deploys:** a person in `project_admins`, who holds `roles/editor`, `roles/resourcemanager.projectIamAdmin`, `roles/run.admin` and `roles/iam.serviceAccountAdmin` in project 2 (ADR-030, ADR-036), or `ci-writer` through the `Deploy serving` workflow. A person also needs Docker and Application Default Credentials (`gcloud auth application-default login`, human only).
- **What `ci-writer` holds for this:** `roles/run.developer` on project 2 and `roles/iam.serviceAccountUser` on `brt-serving` only, so it can deploy a revision that runs as `brt-serving` and nothing else. It is usable from `main` only (ADR-030).
- **Who can call `brt-model`.** Run on `d7-docs` at `669a012` on 2026-11-29:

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

Why: the image is tagged and labelled with the first 12 characters of `HEAD` (`git-commit`), and that label must name code that was reviewed and merged. A feature branch or a stale checkout would put other code in an image whose label looks like `main`'s. With `--dry-run` both checks only print a warning (`warning: ... (a real deploy stops here)`) and the dry run goes on.

A refusal exits 2 with one line. The three, as the code prints them:

```
deploy failed at step tree: HEAD <12 hex> is not the tip of origin main <12 hex>; deploy from an up-to-date main checkout
deploy failed at step tree: cannot fetch origin main (<git's first line>); deploy from an up-to-date main checkout
deploy failed at step tree: uncommitted changes under Serving, docs/contracts/schemas, Frontend, Model-Development/requirements.lock; the image must come from a commit:
```

The third is followed by the changed paths. The fix is always the same: check out the current `main`, with nothing changed, and run again.

## Deploy

**By a person**, on an up-to-date `main` checkout, from the repo root. Run on main at `df5a8d7` on 2026-11-26:

```bash
python3 -m venv ~/brt-deploy-venv && ~/brt-deploy-venv/bin/pip install -q -r Serving/requirements-deploy.txt -c Model-Development/requirements.lock
~/brt-deploy-venv/bin/python Serving/scripts/deploy.py --keep ~/brt-prod-model
```

The script resolves the registry's `production` alias to a version (`--version <id>` deploys another one), downloads every file the version's `metadata.json` lists, checks every sha256, builds the image for `linux/amd64` with the model as the `model` build context, pushes it, reads the digest and points both services at it. It ends with one line per service: the URL, the revision, the model version and the image by digest. It stops without deploying at the first failure and prints `deploy failed at step <step>: <reason>` (steps: `settings`, `tree`, `credentials`, `resolve`, `download`, `verify`, `build`, `push`, `deploy`), exit code 2. A revision that fails its startup probe makes the deploy fail with the revision's condition message, and the traffic stays on the previous revision (ADR-038, decision 7).

That run resolved `production` to version 1 (MLflow run `148f88ce519341f4b8570db162e4877b`, commit `df5a8d7b814e`) and verified all five files. It pushed `brt-serving:v1-df5a8d7b814e`, digest `sha256:c54f3a696b1f4eb541628f2e71d7028416bf8171fdcc7852a4ca867cdd6ea51a`, and the new revisions were `brt-model-00002-5pm` and `brt-web-00002-qk7`.

**Through the workflow.** The `Deploy serving` workflow (`.github/workflows/deploy-serving.yml`) has one trigger, `workflow_dispatch`, and its job runs only when the ref is `main`. Open the Actions tab, pick `Deploy serving`, run it on `main`, and leave `version` empty for the production alias or give a version id. It authenticates as `ci-writer` through Workload Identity Federation (no key), installs the same two packages and runs the same script. Two deploys never overlap: a second waits for the first.

The first run, run `45904597092` (event `workflow_dispatch`, branch `main`, commit `df5a8d7`), succeeded in 2m14s, run on main at `df5a8d7` on 2026-11-26. Its revisions were `brt-model-00003-w8z` and `brt-web-00003-pml`, digest `sha256:98057634ba8903b1dc52c5de521a2be5082486a75fd545d9011fa943cfe4a9a2`. The digest differs from the laptop build's only because the layers' timestamps differ: the base, the packages and the model are the same.

## Check a deploy

After a deploy, from the repo root:

1. **The revisions.** Run on `d7-docs` at `669a012` on 2026-11-29:

   ```bash
   for s in brt-model brt-web; do gcloud run revisions list --service=$s --project=boston-resilience-twin-p2 --region=us-east1; done
   for s in brt-model brt-web; do gcloud run revisions list --service=$s --project=boston-resilience-twin-p2 --region=us-east1 --format='value(metadata.name,metadata.labels.model-version,metadata.labels.git-commit)'; done
   ```

   The first prints each service's revisions with `ACTIVE` `yes` on the one taking traffic and who deployed it (a person's login, or `ci-writer`). The second prints each revision with its `model-version` and `git-commit` labels. The two revisions Terraform made from the placeholder have no labels. After run `45904597092` the newest revision of each service read `1` and `df5a8d7b814e`.

2. **The checks.** `M` and `W` are the service URLs. The `curl` lines ran on main at `df5a8d7` on 2026-11-26, with `M` and `W` holding the URLs the two `gcloud run services describe` lines print. The describe lines ran on `d7-docs` at `669a012` on 2026-11-29 and printed the same URLs:

   ```bash
   M=$(gcloud run services describe brt-model --project=boston-resilience-twin-p2 --region=us-east1 --format='value(status.url)')
   W=$(gcloud run services describe brt-web --project=boston-resilience-twin-p2 --region=us-east1 --format='value(status.url)')
   curl -s -o /dev/null -w 'model, no token: %{http_code}\n' $M/health; curl -s -w '  web: %{http_code}\n' $W/health
   curl -s -w '  model, with token: %{http_code}\n' -H "Authorization: Bearer $(gcloud auth print-identity-token)" $M/health; curl -s -o /dev/null -w 'web forecast 1999-01-01: %{http_code}\n' $W/forecasts/1999-01-01
   ```

   Expected, and what each result is for:

   - `model, no token: 403`: Cloud Run refuses an unauthenticated call before any of our code runs.
   - `web: 200` with `{"status":"ok"}`: the public service is up.
   - `model, with token: 200` with `"model_version":"1"` and the run id `148f88ce519341f4b8570db162e4877b` (after the deploys above): the model passed its hash and threshold checks. A 503 with a `reason` means it failed one; that revision never becomes ready, so look for `model_not_loaded` in the logs (below).
   - `web forecast 1999-01-01: 404`, not 403: `brt-serving` can read `forecasts/` and there is no file for that date. A 403 means the project 1 grant is missing (`serving_forecasts_reader` in `Deployment/terraform/iam.tf`). A 502 means the bucket call failed.

3. **Parity with the training code.** The deployed service must return the probabilities that the training image gives for the same model, to within 1e-9. It needs `~/brt-prod-model` from the deploy (`--keep`), the training image `brt-train:local` ([Model Development README](../../Model-Development/README.md#run-it-without-our-cloud)) and `features.parquet`, which `parity.py` reads for the Arrow types of the inputs. Run on main at `df5a8d7` on 2026-11-26, with `M` set as above:

   ```bash
   P=(docker run --rm --network host -v "$PWD/Serving/scripts:/parity:ro" -v "$PWD/docs/contracts/fixtures/predict:/request:ro" -v "$PWD/Serving/tests/data:/nulls:ro" -v "$HOME/brt-prod-model:/model:ro" -v "$PWD/Data-Pipeline/data/processed/features.parquet:/features.parquet:ro" brt-train:local python /parity/parity.py --model-dir /model --url "$M")
   "${P[@]}" --request /request/request.json --token "$(gcloud auth print-identity-token)" | tail -2
   "${P[@]}" --request /nulls/request_nulls.json --token "$(gcloud auth print-identity-token)" | tail -2
   ```

   Each ends `max absolute difference 0 over 24 units (tolerance 1e-09): PASS` (exit 0; a difference above 1e-09 prints `FAIL` and exits 1). The first request is the contract's fixture, the second has nulls in the inputs that may be null. Both passed against the laptop deploy's `brt-model-00002-5pm`. The fixture request was run again against `brt-model-00003-w8z`, the workflow's revision, and passed.

4. **No drift from Terraform.** Run on `d7-docs` at `669a012` on 2026-11-29, and on main at `df5a8d7` on 2026-11-26 after the first deploy:

   ```bash
   terraform -chdir=Deployment/terraform-project2 plan -no-color | grep -E 'No changes|Plan:'
   ```

   It prints `No changes. Your infrastructure matches the configuration.` A `Plan:` line means Terraform and the project differ. After a deploy the usual cause is a field the deploy changed that `ignore_changes` does not list ("Change the infrastructure" below).

## Read the logs

Both services write JSON lines to stdout, which Cloud Run sends to Cloud Logging in project 2. Read them with `gcloud logging read`. Run on `d7-docs` at `669a012` on 2026-11-29:

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="brt-model" AND jsonPayload.event="predict"' --project=boston-resilience-twin-p2 --freshness=7d --limit=3 --format='value(timestamp,resource.labels.revision_name,jsonPayload)'
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="brt-web" AND httpRequest.status>=400' --project=boston-resilience-twin-p2 --freshness=7d --limit=4 --format='value(timestamp,httpRequest.requestMethod,httpRequest.requestUrl,httpRequest.status)'
```

The first prints one line per `/predict` call: the time, the revision and `event=predict;latency_ms=...;model_version=1;rows=24;status=200`. The second prints each `brt-web` request that failed, such as the `404` for `/forecasts/1999-01-01` in the checks. To see why a revision's model did not load, replace the `predict` filter with `jsonPayload.event="model_not_loaded"` and print `jsonPayload.reason`; it prints nothing when every revision loaded its model (`model_loaded` is the other event). `--freshness` and `--limit` bound the output; raise them to look further back.

## Change the infrastructure

Terraform creates the two services with a public placeholder image and owns everything about them except what a deploy changes:

- **Terraform owns** (`Deployment/terraform-project2/cloud_run.tf` and `iam.tf`): the environment (`SERVING_ROUTES`, and `FORECASTS_ROOT` on `brt-web`), the scaling limits, the CPU and memory, the startup probe, the runtime account `brt-serving`, the traffic setting (latest revision, 100 percent) and the invoker bindings. The one project 1 piece, `brt-serving`'s read grant on `forecasts/`, is in `Deployment/terraform/iam.tf`.
- **The deploy owns exactly what `lifecycle.ignore_changes` lists:** the container image, the template labels, the revision name, and the `client` and `client_version` fields the API sets. That is why a later apply does not roll a deployed revision back, and why the plan in "Check a deploy" prints `No changes` after one.
- **If the deploy script starts changing another field,** add it to `ignore_changes` in the same PR, or the next apply reverts it. `traffic` is still Terraform's.
- **The script checks its own settings.** It refuses a service whose live `SERVING_ROUTES` differs from `Serving/deploy.csv`, with a message that sends you to the plan.

To change any of this, change the `.tf` file in a reviewed PR and follow the existing steps: [Project 2 infrastructure, Apply (human only)](../runbook.md#apply-human-only), and [Project 1 infrastructure, Apply](../runbook.md#apply) for the bucket grant. Apply project 2 first, because the project 1 grant names an account that project 2 creates. Print the plan before every apply, and read the cost below.

## Cost

From [ADR-038](../decisions/ADR-038-serving-on-cloud-run.md) (decision 5, "Consequences" and "Where it breaks"); the numbers are its, not measured here.

- **Idle:** Cloud Run is free at idle. Both services scale to zero (minimum instances 0) and bill CPU only while a request is served. What remains is the stored images in `brt-images`, cents a month.
- **Per deploy:** one image of about 1 GB uncompressed in `brt-images`, which has no cleanup policy, so the images add up (the repository's rate is in "Cost before you apply" under "Project 2 infrastructure"). A deploy host or runner does the build; the evening run's `/predict` call costs cents.
- **Worst case:** a sustained flood of requests to the public `brt-web`. Its maximum is one instance, so one instance running all month is about 66 dollars at list price before the free tier, plus 40 cents per million requests it serves and egress. Nothing stops that spend except the budget alerts ([Budget alerts](../runbook.md#budget-alerts)). ADR-038 "Where it breaks" names the first move.

## Not covered here

- **Rollback:** no step is written here yet.
- **Teardown:** not written here; ADR-038 "Consequences" names the resources a teardown removes.
