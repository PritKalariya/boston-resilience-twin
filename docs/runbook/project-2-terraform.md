# Runbook: Project 2 infrastructure (Terraform)

## Project 2 infrastructure (Terraform)

Config lives in `Deployment/terraform-project2/` (#105, ADR-030). It covers project 2 only
(`boston-resilience-twin-p2`, ADR-009): its APIs, the Docker repository `brt-images`, the model
bucket `boston-resilience-twin-p2-models`, the Workload Identity pool and provider for GitHub
Actions, the service accounts `ci-reader` and `ci-writer` with their grants, the custom role
`modelRegistrar`, the $50 budget and teammate access. It shares nothing with project 1's
config: its own state, its own variables. What each resource is for is in
`Model-Development/README.md`, "Project 2 infrastructure". Every command below was run on main
(`b9d69ce`) on 2026-11-14, except `apply`, the bootstrap and the teardown, which are human only.

State is in the GCS bucket `boston-resilience-twin-p2-tfstate` under the prefix `project2`, in
project 2. That bucket, the project and its billing link were created by hand once (ADR-030,
"Bootstrap"), before the first `terraform init`, and Terraform never manages them.

Calls with your own login bill a quota project. gcloud's default project is project 1, where
the Billing Budgets call is refused (`USER_PROJECT_DENIED`), so pass
`--project=boston-resilience-twin-p2` or `--billing-project=boston-resilience-twin-p2` as below.
The Terraform config sets its own (`versions.tf`).

### Cost before you apply

| Resource | Running | Idle |
|---|---|---|
| APIs, the Workload Identity pool and provider, the service accounts, the custom roles, IAM grants, the budget | $0 | $0 |
| Vertex AI Model Registry (model versions and aliases) | $0: no endpoint is created (endpoints bill by the hour) | $0 |
| `brt-images` (Artifact Registry: $0.10 per GB a month after 0.5 GB free, [pricing](https://cloud.google.com/artifact-registry/pricing)) | about $0.65 a month at 7,035 MB on 2026-12-02, before the cleanup policy's first pass | same; every main run adds a training image of about 0.25 GB compressed, so about $0.025 a month more per run |
| `boston-resilience-twin-p2-models` (Cloud Storage Standard, us-east1: $0.020 per GB a month, [pricing](https://cloud.google.com/storage/pricing)) | cents: a version's files are under 1 MB (about 200 KB for XGBoost) | same |
| Cloud Run, `brt-model` and `brt-web` (#161, [pricing](https://cloud.google.com/run/pricing)) | cents a month at the evening run's load, one `/predict` call a day plus the map page's visits ([ADR-038](../decisions/ADR-038-serving-on-cloud-run.md)). The worst case, a request flood on the public `brt-web`, is in [Serving, Cost](serving.md#cost) | $0: both scale to zero and bill CPU only while a request is served |
| The response agent (#173): Gemini on Vertex AI and the Cloud Run service `brt-agent` | $0 until the evening run calls it (part 3 of #173). Then one request an evening: Gemini about 1.3 cents, at most about 35 cents if every call the daily cap allows is used, and Cloud Run inside its free tier ([The agent service (#173)](#the-agent-service-173)) | $0: `brt-agent` scales to zero, and Gemini bills per call |
| **Total** | **about $0.65 a month on 2026-12-02 plus cents for Cloud Run, plus about 1.3 cents an evening for Gemini once the evening run calls the agent** | **about $0.65 a month** |

### Cleanup policy on `brt-images` (#176)

`artifact_registry.tf` sets three rules. Artifact Registry deletes what the DELETE rule matches
unless a KEEP rule also matches it; it runs about once a day, so a change takes up to a day to show.

| Rule | Action | Matches |
|---|---|---|
| `delete-untagged-after-7-days` | DELETE | any untagged image older than 7 days |
| `keep-training-images` | KEEP | every `brt-train` image, tagged or not: each registry version records the digest of one, and every deploy scores the fixture in that image (ADR-042, decision 4) |
| `keep-recent-serving-images` | KEEP | the 10 newest `brt-serving` images, tagged or not: Cloud Run revisions run one by digest, and the live one can be untagged |

An image becomes untagged when its tag is pushed again: a rerun of a main model run on the same
commit (`brt-train`), or a second deploy of the same model version and commit (`brt-serving`). On
2026-12-02 the repository held two untagged `brt-train` images that no registry version names, and
one untagged `brt-serving` image that both live revisions run, which the KEEP rule protects. The
first pass on 2026-12-03 deleted the two `brt-train` images, before the training rule kept untagged
ones too (#207 review, 2026-12-04).

What it does not do:

- **No training image is ever deleted**, and no tagged serving image, so the total still grows:
  about $0.025 a month with each main run (a `brt-train` image, kept tagged or not), and about 1 GB
  uncompressed with each deploy (a `brt-serving` image tagged `v<version>-<commit12>`). 100 more
  main runs add about $2.50 a month.
- **Why every training image is kept.** A rerun of a main model run on the same commit, by hand or
  by `monitor.yml`'s retrain dispatch (#163), moves the commit's tag to the new image and leaves an
  earlier version's recorded digest untagged. Every deploy pulls the version's own training image
  to score the fixture (`deploy.yml`, `rollout.py expected`, ADR-042 decision 4), so deleting that
  image would stop every later deploy of that version at "Score the fixture". Keeping untagged
  training images costs the same $0.025 a month each. Check what a version records with
  `gcloud ai models list-version <model id> --region=us-east1 --project=boston-resilience-twin-p2 --format='value(versionId,containerSpec.imageUri)'`.
- **A serving image older than the 10 newest** is not protected: rolling Cloud Run back to a
  revision that old fails once its untagged image is gone. Redeploy instead. Deploys can come
  several a day (five `brt-serving` images on 2026-12-03, three of them untagged), so the 10 cover
  recent revisions, not weeks.

Check the policy and the size:

```bash
gcloud artifacts repositories describe brt-images --location=us-east1 --project=boston-resilience-twin-p2 \
  --format='value(sizeBytes,cleanupPolicies)'
gcloud artifacts docker images list us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images \
  --include-tags --project=boston-resilience-twin-p2
```

Budget is $50 of credits per member and is not pooled; project 2 runs on the owner's credits.

### Delete an orphaned model folder (bucket admin only)

A push that failed after uploading leaves a folder in the model bucket that no registry version
names ([Training](training.md), "A push that failed after uploading"). `ci-writer` cannot delete;
a project admin runs this. The bucket is versioned, so `--all-versions` is needed, or the old
copies stay and keep costing. The bucket also has Cloud Storage's default soft delete (7 days,
`gcloud storage buckets describe gs://boston-resilience-twin-p2-models --format='value(soft_delete_policy)'`
prints `retentionDurationSeconds=604800`), so a deleted folder can be restored, and is billed, for
7 days; after that it is gone.

```bash
P=boston-resilience-twin-p2
M=$(gcloud ai models list --region=us-east1 --project=$P --filter='displayName=surge-forecast' --format='value(name.basename())')
comm -23 \
  <(gcloud storage ls "gs://$P-models/surge-forecast/*/" --project=$P | grep '/$' | sed "s#gs://$P-models/##" | sort) \
  <(gcloud ai models list-version $M --region=us-east1 --project=$P --format='value(versionDescription)' \
      | grep -o 'surge-forecast/[^ ,;"]*' | sort -u)    # folders no version names
```

The listing covers every `surge-forecast/ci-<model>/` folder, whichever model won the run.
Delete only a folder the last line prints, and only when no model run is in progress (a push
uploads its files before it registers the version):

```bash
gcloud storage rm -r --all-versions gs://$P-models/<folder>    # the folder as printed
```

On 2026-12-02 it printed one folder, `surge-forecast/ci-lightgbm/62549346f19742d9bde018608d421394/`
(7 objects, 173 KiB, uploaded 2026-11-15 by the push that failed before #153), deleted the same
day; on 2026-12-03 the listing printed nothing.

### Apply (human only)

Never run by Claude Code. One time, if not already done:

```bash
gcloud auth application-default login
```

Then:

```bash
cd Deployment/terraform-project2
cp terraform.tfvars.example terraform.tfvars   # the billing account (gcloud billing accounts list) and project_admins
terraform init
terraform fmt -check && terraform validate     # prints "Success! The configuration is valid."
terraform plan -var-file=terraform.tfvars -out=project2.tfplan
terraform apply project2.tfplan
rm project2.tfplan
```

`terraform.tfvars` and `project2.tfplan` are gitignored (`*.tfvars`, `*.tfplan`; `git check-ignore -v
project2.tfplan` names the rule). Never commit either: both hold the billing account id, the plan
file in the budget resource. A plan prints that id in the budget's resource id, so do not paste plan output
into an issue or PR without removing it.

Run `terraform plan -var-file=terraform.tfvars` once more after the apply. On main it prints
`No changes. Your infrastructure matches the configuration.`, the check that the config matches
the project.

A grant to a teammate in `project_admins` who has never signed in to Google Cloud fails with
"User ... does not exist", as in project 1: they sign in once, then the apply is run again.

### Read the outputs

```bash
cd Deployment/terraform-project2 && terraform output
```

It prints `ci_reader_email`, `ci_writer_email`, `image_repository`
(`us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images`), `model_bucket`, `project_number`
(`570429679915`) and `workload_identity_provider`
(`projects/570429679915/locations/global/workloadIdentityPools/github/providers/github-oidc`).
They are public identifiers: `.github/workflows/model.yml` writes the provider and both emails in its
two auth steps. If one changes (a recreated pool or account), change `model.yml` in the same PR.
The model service adds `serving_runtime_email` and `serving_service_urls` (#161), and the agent
service `agent_runtime_email` and `agent_service_url` (#173, below).

### The agent service (#173)

Part 2 of #173 adds the agent service of ADR-044: `agent.tf` in this config, and two grants in
`Deployment/terraform/iam.tf` (project 1). Unlike the rest of this file, the commands in this
subsection have not been run yet: the check needs the apply, and the teardown is human only.

| Project | Resource | For |
|---|---|---|
| 2 | Service account `brt-agent` | The service's runtime identity |
| 2 | Custom role `geminiCaller` (`aiplatform.endpoints.predict` only), bound to `brt-agent` | Its Gemini calls (ADR-044 decision 10) |
| 2 | Cloud Run service `brt-agent` | Private; 0 to 1 instance, one request at a time, 1 vCPU and 512Mi, a 300 s timeout, `GEMINI_PROJECT` set. It starts on the placeholder image |
| 2 | `roles/run.invoker` on `brt-agent` for `airflow-vm-sa` | The evening run's `POST /brief` (part 3 of #173) |
| 2 | `roles/iam.serviceAccountUser` on the `brt-agent` account for `ci-writer` | Deploying a revision that runs as `brt-agent` |
| 1 | `roles/storage.objectViewer` on the data bucket for `brt-agent` | Reading the forecast, the manifest, the forecast rows file and the monitoring files |
| 1 | `roles/storage.objectUser` for `brt-agent`, conditioned to `forecasts/*.brief.json` | Writing and replacing the brief |

**Kirtan, the project 2 owner, applies project 2 first** ("Apply (human only)" above). Creating the
custom role `geminiCaller` needs `iam.roles.create`, which no role of the project 2 admins holds
(ADR-036 left `roles/iam.roleAdmin` out). **Then Prit applies project 1**
([Project 1 infrastructure, Apply](project-1-terraform.md#apply)), because the project 1 grants name
the account project 2 creates. Each plan adds its project's rows above.

**Check** (needs read access to project 2):

```bash
gcloud run services describe brt-agent --region=us-east1 --project=boston-resilience-twin-p2 --format='value(status.url)'
gcloud run services get-iam-policy brt-agent --region=us-east1 --project=boston-resilience-twin-p2
```

The first prints the service's URL, `agent_service_url` in the outputs. The second has one binding:
`roles/run.invoker` for `serviceAccount:airflow-vm-sa@boston-resilience-twin.iam.gserviceaccount.com`.
Until a deploy puts the agent's image on it, the service runs the placeholder image and nothing calls it.

**Deploy** (the second PR of part 2). `.github/workflows/agent-deploy.yml` builds the agent image, puts it on
`brt-agent` by digest and smoke-tests it with a dry run of the newest forecast's brief, after each merge to
`main` that changes the image and from the Actions tab ([`Agents/README.md`, "Deploy"](../../Agents/README.md#deploy)).
It needs no apply: `ci-writer` already pushes to `brt-images`, holds `roles/run.developer` (which calls the
service too) and may act as `brt-agent`. The new revision serves as soon as it is ready. To put back the image a
deploy replaced, run "Agent deploy" from the Actions tab on `main` with the digest that the run's last line
names as `image_digest`. A run that fails at step `tree` with "is not the tip of origin main" started before a
newer merge to `main`; if that merge did not change the image, no later run follows, so run "Agent deploy" again
from the Actions tab on `main`.

**Cost** (ADR-044, "Consequences"):

- **Idle:** $0. The service scales to zero and bills CPU only while a request is served; the account,
  the role and the grants are free.
- **Per evening,** once the evening run calls it (part 3): one request. Gemini costs about 1.3 cents,
  and at most about 35 cents if every call the daily cap allows is used. Both are at the standard price
  for `gemini-3.8-flash` at the `global` endpoint (`Agents/config/brief.csv`), which starts on
  January 1, 2027: $1.50 per million input tokens and $7.50 per million output tokens, thinking
  included. Through December 31, 2026 an introductory $0.75 and $3.75 applies
  ([Vertex AI pricing](https://cloud.google.com/vertex-ai/generative-ai/pricing), read 2026-12-04).
  Cloud Run's share stays inside its free tier.
- **Per deploy:** one image of about 110 MB compressed in `brt-images`, about 1 cent a month while it
  is kept (the repository's rate is in "Cost before you apply"). Each image keeps its commit's tag, so the
  cleanup policy never deletes it. The smoke test's dry run adds about 1.3 cents of Gemini, at most about
  10 cents if it takes all three calls. The size is the runtime image that
  `Agents/README.md` builds, measured on 2026-12-04: `docker save agents | wc -c` gave 109,448,192
  bytes, with Docker Desktop's containerd image store, which saves the layers compressed.

**Tear down only the agent (human only).** Project 1 first, so no grant is left naming a deleted account:

```bash
cd Deployment/terraform
terraform destroy -var-file=terraform.tfvars -target=google_storage_bucket_iam_member.agent_brief_writer -target=google_storage_bucket_iam_member.agent_reader
cd ../terraform-project2
terraform destroy -var-file=terraform.tfvars -target=google_cloud_run_v2_service.agent -target=google_project_iam_member.agent_gemini -target=google_project_iam_custom_role.gemini_caller -target=google_service_account.brt_agent
```

Destroying the service and the account also destroys the grants on them (the invoker and `ci-writer`'s
actAs). Then remove `agent.tf` and the two project 1 grants in a reviewed PR, or the next apply creates
them again. A deleted custom role's id is held, as for `modelRegistrar` in "Tear down (human only)":
`geminiCaller` can be undeleted for 7 days and cannot be reused for 37.

### The metrics scope grant (#171)

#171's dashboard and Cloud Run alert policy read project 2's metrics in project 1: project 1's
config adds project 2 to project 1's metrics scope (`google_monitoring_monitored_project.project_2`
in `Deployment/terraform/monitoring.tf`). Whoever applies that needs `monitoring.metricsScopes.link`
in both projects, and Editor does not hold it. So `admin_roles` in `iam.tf` gives every member of
`project_admins` `roles/monitoring.metricsScopesAdmin`, which holds that one permission and
read access to projects ([ADR-049](../decisions/ADR-049-project-2-metrics-scope-role.md)).

**Kirtan, the project 2 owner, applies project 2 first** ("Apply (human only)" above): the plan adds
one `google_project_iam_member.admins` per member of `project_admins`. **Then Prit applies project 1**
([Project 1 infrastructure, Apply](project-1-terraform.md#apply)), which creates the link. In the
other order, project 1's apply fails at the link with a permission error naming
`monitoring.metricsScopes.link`, and is run again after project 2's.

**Check** (needs read access to project 2):

```bash
gcloud projects get-iam-policy boston-resilience-twin-p2 --flatten='bindings[].members' \
  --filter='bindings.role:roles/monitoring.metricsScopesAdmin' --format='value(bindings.members)'
```

It prints one `user:` line per member of `project_admins`. Before the apply it prints nothing (run on
2026-12-05).

**Cost:** none; IAM grants are free.

**Teardown, in this order** (ADR-049):

1. Remove project 1's link: take `google_monitoring_monitored_project.project_2` out of project 1's
   config in a reviewed PR and Prit applies project 1, or tear down project 1 in full
   ([Project 1, Tear down](project-1-terraform.md#tear-down)).
2. Then remove the role from `admin_roles` in a reviewed PR and apply project 2.

Removing the link needs the role in project 2 too. If the role goes first (for example with the
other two when Deployment ends), project 1's destroy of the link fails with a permission error
naming `monitoring.metricsScopes.link`; grant the role again, remove the link, then remove the role.

### Check the CI identities

```bash
P=boston-resilience-twin-p2
gcloud iam workload-identity-pools providers describe github-oidc --project=$P --location=global \
  --workload-identity-pool=github --format='value(state,attributeCondition)'
for sa in ci-reader ci-writer; do
  gcloud iam service-accounts keys list --iam-account=$sa@$P.iam.gserviceaccount.com --managed-by=user --format='value(name)' | wc -l
  gcloud iam service-accounts get-iam-policy $sa@$P.iam.gserviceaccount.com --format='value(bindings.members)'
done
gcloud iam roles describe modelRegistrar --project=$P --format='value(includedPermissions)'
gcloud artifacts repositories get-iam-policy brt-images --location=us-east1 --project=$P \
  --format='table(bindings.role,bindings.members)'
```

On main the first prints `ACTIVE` and
`assertion.repository_id == '1404951557' && assertion.repository_owner_id == '71484962'`. Each
account lists `0` user-managed keys; `ci-reader` is bound on `.../attribute.repository_id/1404951557`
(any run of the repository) and `ci-writer` on `.../attribute.ref/refs/heads/main` (main only). The
role prints
`aiplatform.models.get;aiplatform.models.list;aiplatform.models.update;aiplatform.models.upload;aiplatform.operations.list`.
The repository policy (run on 2026-11-15) lists `roles/artifactregistry.reader` for
`service-570429679915@gcp-sa-aiplatform.iam.gserviceaccount.com`, the Vertex AI service agent (#153),
and `roles/artifactregistry.writer` for `ci-writer`. A key in either list is a leak: delete it (`gcloud iam service-accounts keys delete`) and tell the
team. The organization also enforces `iam.disableServiceAccountKeyCreation`, so a new key cannot be
made.

Project 1's read grant for both accounts on `boston-resilience-twin-data` is in project 1's config
(`Deployment/terraform/iam.tf`, `ci_data_bucket_reader`) and only a project 1 admin can read the
bucket policy; a model workflow run whose "Pull the training data" step passes shows it works.

### A failed auth step in the model workflow

The steps "Authenticate to Google Cloud (ci-reader)" and "(ci-writer)" in `model.yml` exchange the
run's OIDC token through the provider above.

- **A fork pull request** has no OIDC token and fails here by design. A maintainer reruns it from a
  branch of this repository.
- **`ci-writer` outside main**: `model.yml` uses it only when `MAIN_RUN` is true. Any other ref is
  refused by the `refs/heads/main` binding when the auth step asks for a token. Do not widen the binding: pull requests must not push images or register models.
- **Both refused on main**: the repository was recreated or moved, so its numeric ids no longer
  match the provider's condition or `ci-reader`'s binding. Update `github_repository_id` and
  `github_repository_owner_id` in `variables.tf`
  (`gh api repos/PritKalariya/boston-resilience-twin -q '.id, .owner.id'`) and apply. A rename alone
  changes nothing.
- **Auth passes, a later call is refused** (403 on the image push, the model bucket or Vertex AI): a
  grant in `iam.tf` is missing or was changed by hand. Compare with the plan; never fix it with a
  broader role in the console.
- **Upload refused with 400, naming the Vertex AI Service Agent and `brt-images`**: the agent's
  `artifactregistry.reader` grant is missing, not a `ci-writer` role. See
  [Model registry (#111, ADR-006)](training.md#model-registry-111-adr-006).

### Budget alerts

The budget emails at 25, 50 and 80 percent of $50 spent before credits, and when the month's
forecast crosses 80 percent. It has no notification channel, so the recipients are Google's
default: the Billing Account Administrators and Billing Account Users of the billing account, which
is the project 2 owner. Teammates in `project_admins` hold project roles only and get no alert; to
alert someone else, add a monitoring notification channel to `budget.tf` in a reviewed PR.

The budget lives on the billing account, not in the project. Reading it needs a billing account
role, `roles/billing.viewer` or above (the owner has it); a project role such as `roles/editor`
is refused. To check it is there, without printing the billing account id:

```bash
cd Deployment/terraform-project2
BA=$(awk -F'"' '/^billing_account/{print $2}' terraform.tfvars)
gcloud billing budgets list --billing-account="$BA" --billing-project=boston-resilience-twin-p2 \
  --format='table(displayName,amount.specifiedAmount.units,budgetFilter.creditTypesTreatment,thresholdRules.len())'
unset BA
```

It prints `boston-resilience-twin-p2 credit`, `50`, `EXCLUDE_ALL_CREDITS` and `4`. An alert at 50
percent or more means something is running that should not be: an endpoint, or `brt-images` grown
large. Look in the project's billing report by service.

`terraform destroy` removes the budget. Deleting the project alone does not: the budget stays on the
billing account, filtered on a project that no longer exists, until it is deleted there
(`gcloud billing budgets delete`, with the same billing role) or by a destroy run first.

### Tear down (human only)

The model bucket has `force_destroy = false`, so a destroy fails while it holds files. Empty it
first, deliberately, only when no registered version is needed (every version's files are there,
and a rollback needs them):

```bash
gcloud storage rm -r --all-versions gs://boston-resilience-twin-p2-models/**
```

Project 1's link to project 2's metrics must go first: a project 2 destroy removes the
metrics scope grant, and project 1 then cannot remove the link ([The metrics scope grant
(#171)](#the-metrics-scope-grant-171), ADR-049).

Then destroy the project 2 resources:

```bash
cd Deployment/terraform-project2
terraform destroy -var-file=terraform.tfvars
```

A destroy cannot simply be undone by applying again: Google keeps deleted Workload Identity pools,
providers and custom roles for a while, their ids cannot be reused meanwhile, and an apply in that
window fails with "already exists".

- **The pool `github` and the provider `github-oidc`**: held for 30 days, and can be undeleted all that
  time. Undelete and import them:

  ```bash
  P=boston-resilience-twin-p2
  gcloud iam workload-identity-pools undelete github --location=global --project=$P
  gcloud iam workload-identity-pools providers undelete github-oidc --workload-identity-pool=github --location=global --project=$P
  terraform import -var-file=terraform.tfvars google_iam_workload_identity_pool.github projects/$P/locations/global/workloadIdentityPools/github
  terraform import -var-file=terraform.tfvars google_iam_workload_identity_pool_provider.github projects/$P/locations/global/workloadIdentityPools/github/providers/github-oidc
  ```

- **The custom role `modelRegistrar`**, by days since the destroy:
  - **Days 1 to 7**: undelete and import it:

    ```bash
    P=boston-resilience-twin-p2
    gcloud iam roles undelete modelRegistrar --project=$P
    terraform import -var-file=terraform.tfvars google_project_iam_custom_role.model_registrar projects/$P/roles/modelRegistrar
    ```

  - **Days 8 to 37**: it is pending permanent deletion. `gcloud iam roles undelete` fails and the id
    cannot be reused. Wait, or change `role_id` in `iam.tf` (for example `modelRegistrar2`) in a
    reviewed PR and apply.
  - **After day 37**: the id is free; apply normally.

Then plan, and apply what remains. A deleted project's id can never be reused, so after `gcloud projects delete`
below, project 2 cannot come back under the name `boston-resilience-twin-p2`: a new project means a
new id, new tfvars and new identifiers in `model.yml`.

The APIs stay enabled (`disable_on_destroy = false`), and the Vertex AI model versions are data, not
Terraform resources: delete them in Vertex AI first if they must go. The state bucket
`boston-resilience-twin-p2-tfstate`, the billing link and the project are outside Terraform. Remove
them by hand, last (ADR-030):

```bash
gcloud storage rm -r --all-versions gs://boston-resilience-twin-p2-tfstate
gcloud projects delete boston-resilience-twin-p2
```
