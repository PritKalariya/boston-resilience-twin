# Runbook: Project 1 infrastructure (Terraform)

## Project 1 infrastructure (Terraform)

Config lives in `Deployment/terraform/`. It covers project 1 only (ADR-009):
the Airflow VM, the data bucket, the VM service account, the empty secret
slots (three API keys, five Airflow secrets, the Slack webhook and the Slack
token of the alert policies), the project 1 APIs, IAM, and the Cloud
Monitoring dashboard and alert policies ([Alert policies and dashboard (#171)](monitoring.md#alert-policies-and-dashboard-171)). Nothing for Cloud Run, Artifact Registry,
Vertex, or Gemini.

State is in the GCS bucket `boston-resilience-twin-tfstate` under the prefix
`project1`. That bucket is not managed by Terraform.

The data bucket `boston-resilience-twin-data` has object versioning on, so an
overwritten raw pull is kept as a noncurrent version. A lifecycle rule deletes
noncurrent versions 30 days after they become noncurrent, which bounds the cost
of keeping every overwrite. Live objects are never deleted by the rule, so a
mistaken overwrite can still be rolled back inside that 30-day window. Confirm
the rule on the bucket with:

```bash
gcloud storage buckets describe gs://boston-resilience-twin-data \
  --format="default(lifecycle_config)"
```

### Cost before you apply

| Resource | Running | Stopped or idle |
|---|---|---|
| `airflow-vm` (e2-medium, us-east1) | about $24.46 a month | $0 of compute |
| 30 GB pd-balanced boot disk | about $3 a month | about $3 a month, billed even when the VM is stopped |
| Ephemeral external IPv4 | about $3.65 a month ($0.005/hour) | $0, released when the VM stops |
| `boston-resilience-twin-data` bucket | storage charged per GB stored | same |
| Service account, secret slots, IAM, API enablement | $0 | $0 |
| **Total** | **about $31.11 a month** | **about $3 a month** |

Budget is $50 of credits per member and is not pooled. The VM runs 24/7 only
for the live run and for tests, and is stopped otherwise (ADR-029).

### Apply

One time, if not already done:

```bash
gcloud auth application-default login
gcloud config set project boston-resilience-twin
```

Then:

```bash
cd Deployment/terraform
cp terraform.tfvars.example terraform.tfvars   # fill in the real addresses
terraform init
terraform plan -var-file=terraform.tfvars -out=tfplan
terraform apply tfplan
```

`terraform.tfvars` and `tfplan` are gitignored. Never commit either.

Run `terraform plan` once more after the apply. A clean plan ("No changes")
is the check that the config matches what is actually in the project.

### Adding a secret value

Terraform creates the secret slots empty. Values are added by hand and never
go into a `.tf` file, a tfvars file, chat, the repo, or a ticket.

Who can: the members listed in the `secret_writers` tfvars variable. They hold
`roles/secretmanager.secretVersionAdder` on the three API key slots
(`local.secret_ids`), on `slack-alert-webhook` (`local.slack_secret_ids`) and on
`slack-monitoring-token`, the alert policies' Slack token (#171), in
`Deployment/terraform/secrets.tf`, and on nothing else. That is the permission
to add a new version. It is not project wide and it does not let them read the
values back. Only the person who applies reads `slack-monitoring-token`, into
an environment variable for the plan and the apply; Terraform sends it to a
write-only argument, so the state never holds it (ADR-015). Every team member reads the three API keys
(`roles/secretmanager.secretAccessor`); `slack-alert-webhook` and the five
`airflow-*` slots are read by `airflow-vm-sa` only, which also holds
`roles/secretmanager.viewer` on the four optional slots (the three API keys and
the webhook) so the boot render can tell "no version" from a failed read. Writers hold no grant on the
five `airflow-*` slots, so the project owner adds those ([Secrets on the VM (#64, ADR-034)](airflow-vm.md#secrets-on-the-vm-64-adr-034)).

```bash
read -rs VALUE && printf '%s' "$VALUE" | gcloud secrets versions add <secret> --data-file=-; unset VALUE
```

Run it, paste the value at the blank prompt, and press Enter. `read -s` hides
the paste, and `printf '%s'` sends it without a trailing newline. gcloud stores
stdin byte for byte, so a trailing newline would become part of the key and the
NOAA and Census APIs would reject it. The value never appears in shell history,
and `unset` clears it from the shell even if the gcloud call fails.

To confirm a stored value has no trailing newline (prints its last character):

```bash
gcloud secrets versions access latest --secret=<secret> | tail -c 1 | od -An -c
```

If it prints `\n`, add a new version with the command above and disable the
old one. If a value is ever exposed, add a new version with a fresh value and
disable the old version.

### Stop the VM when idle

```bash
gcloud compute instances stop airflow-vm --zone=us-east1-b
```

Start it again with:

```bash
gcloud compute instances start airflow-vm --zone=us-east1-b
```

The external IP is ephemeral, so the VM gets a different address after every
start. Look it up with:

```bash
gcloud compute instances describe airflow-vm --zone=us-east1-b \
  --format='get(networkInterfaces[0].accessConfigs[0].natIP)'
```

SSH goes through OS Login:

```bash
gcloud compute ssh airflow-vm --zone=us-east1-b
```

Two IAM facts make that work, both of them in Terraform: every team member has
`roles/compute.osLogin`, and every team member has
`roles/iam.serviceAccountUser` on `airflow-vm-sa` alone. The second one is
needed because the VM has a service account attached, and logging in to such a
VM counts as acting as that service account. The grant is scoped to the one
service account, not the project.

A grant to a member who has never signed in to GCP fails with
"User ... does not exist". Each member signs in once, then `terraform apply` is
re-run to pick up the grants that failed.

A stopped VM still plans clean: the config ignores the attributes that move on
their own (the ephemeral IP, the resolved boot image, OS Login SSH keys).

### Sudo on the VM

`roles/compute.osLogin`, which every team member has, is SSH without sudo.
Sudo is `roles/compute.osAdminLogin`, and it is held only by the members
listed in the `vm_admins` tfvars variable (the owner and Srikar). The grant is
on the `airflow-vm` instance, not on the project, so it does not follow to any
other VM that project 1 gains later.

Check whether you have it by running any root command over SSH:

```bash
gcloud compute ssh airflow-vm --zone=us-east1-b --command='sudo -n true && echo sudo ok'
```

To give someone sudo, add their `user:` address to `vm_admins` in
`terraform.tfvars` (one line) and apply:

```bash
cd Deployment/terraform
terraform plan -var-file=terraform.tfvars -out=tfplan
terraform apply tfplan
```

Removing the line and applying again takes it away. A member who has never
signed in to GCP fails the same way as the other IAM grants above.

### Tear down

The data bucket has `force_destroy = false`, so a destroy fails while objects
are still in it. Empty it first, deliberately, only when the data is no longer
needed. The 30-day lifecycle rule clears old versions, not live ones, so this
step is still required:

```bash
gcloud storage rm -r --all-versions gs://boston-resilience-twin-data/**
```

Then destroy all Project 1 resources:

```bash
cd Deployment/terraform
terraform destroy -var-file=terraform.tfvars
```

The destroy deletes the Slack channel and the `slack-monitoring-token` secret,
but the Slack app's bot token (#171) stays valid until it is revoked. Revoke it
in the Slack app (its OAuth & Permissions page) as part of the teardown.

**The state bucket is not destroyed by Terraform.** `boston-resilience-twin-tfstate`
is outside this config on purpose, so a destroy cannot delete the state it is
reading. Remove it by hand, last, after the destroy has finished:

```bash
gcloud storage rm -r --all-versions gs://boston-resilience-twin-tfstate
```
