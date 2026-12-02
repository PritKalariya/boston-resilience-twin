# Runbook: Versioned data (DVC)

## Versioned data (DVC)

The DVC remote is `gs://boston-resilience-twin-data/dvc` (`.dvc/config`), a
folder of its own in the data bucket, apart from the raw pulls under `raw/`.
Every team member and `airflow-vm-sa` hold `roles/storage.objectAdmin` on the
bucket (ADR-015), so all of them can pull and push. Storage is about $0.02
per GB a month; noncurrent versions are deleted after 30 days (#48).

DVC reads Google Application Default Credentials, not the `gcloud` login.
On a laptop, log in once:

```bash
gcloud auth application-default login
```

On `airflow-vm` the attached service account is picked up with no login.

### Stages (#18, ADR-024)

`Data-Pipeline/dvc.yaml` holds one stage per `daily_pipeline` step of the full
build (the legacy parse once per year), from the downloads to
`processed/labels.parquet` and `processed/features.parquet`. Each stage runs
`python scripts/pipeline_steps.py <step>`, the same `run_step` the DAG task
calls, so a missing input or key stops it with the DAG's message. Left out: the
two live NWS snapshot tasks (nothing rebuilds past snapshots, and no stage
reads them) and the schedule state in `Data-Pipeline/data/state/`.

On the host (a laptop, or the checkout on airflow-vm), run DVC from `Data-Pipeline/`; `.dvc/` stays at the repo root. Inside the Airflow containers `Data-Pipeline/` is its own bind mount (ADR-029), so DVC runs from `/opt/airflow/repo` there, as `push_data` does ("In Airflow" below):

```bash
cd Data-Pipeline
dvc pull        # team members: the data dvc.lock names
dvc repro       # "Data and pipelines are up to date." after a pull; otherwise runs what changed
dvc status      # which stages changed, without running them
dvc dag         # the stages and their order
```

Without remote access, `dvc repro` rebuilds every stage from the public
sources (about 2 GB of downloads). It needs Python 3.12 with
`Data-Pipeline/requirements.txt`, `NOAA_CDO_TOKEN` in the environment
(`docs/data-access.md`) and `BRT_AS_OF`, the as-of date every stage reads
(ADR-039): `export BRT_AS_OF=$(TZ=America/New_York date +%F)`. A stage that
runs without it stops; a `dvc repro` that runs nothing does not need it. Stages run one after the other, with no retries: a
clean clone took 630 s on a laptop (2026-10-27), 389 s of it the seven downloads, and a
second `dvc repro` 12 s. The data and the DVC cache take about 2.1 GB each.

**Changing a step.** `dvc.yaml` is generated from `pipeline_steps.step_plan`;
do not edit it. After changing `step_plan`, a script's imports or the steps
in `dvc_stages.STEPS`, run:

```bash
python Data-Pipeline/scripts/dvc_stages.py           # rewrite Data-Pipeline/dvc.yaml
python Data-Pipeline/scripts/dvc_stages.py --check   # exit 1 while it is stale (a test checks this too)
```

### Data versions (#40)

A data version is a commit that changes `Data-Pipeline/dvc.lock`, with the
files it names pushed to the remote. The versions so far:

| commit | from | what changed |
|---|---|---|
| `a86e6e5` | #18, the first full build (2026-10-27) | everything, from the public sources |
| `0812b8b` | #94, a rebuild after rebasing onto #18 (2026-10-27) | newer weather, alert and static downloads, so `features.parquet` changed; the 311 parquet files were rewritten with the same rows; `daily_counts` and `labels.parquet` are identical |

**Making one.** From `Data-Pipeline/`, after new public data (the 2026 legacy
311 file and the new-system export refresh daily). `dvc repro` alone does not
download it: the download stages depend only on their code and config, and the
as-of date is not a dependency (ADR-039), so with nothing new on disk DVC
prints `Stage 'ingest_legacy_311' didn't change, skipping`. Fetch first, with
the version's as-of date, then rebuild:

```bash
export BRT_AS_OF=$(TZ=America/New_York date +%F)   # one date for every step and stage (ADR-039)
for s in ingest_legacy_311 ingest_new_311 ingest_noaa_logan ingest_tides ingest_open_meteo ingest_alert_history; do
  python scripts/pipeline_steps.py $s                # replaces a file only when its content changed
done
dvc status                                 # the download stages show "changed outs"
dvc repro                                  # reruns them and everything after; dvc.lock changes
python scripts/dvc_push.py                 # push first, so the commit never points at missing data
git add dvc.lock && git commit
```

A full `daily_pipeline` DAG run fetches the same files and can replace the two
download commands (Srikar, #99).

Do not force the download stages (`dvc repro -f ingest_...`) to make a version.
Without the schedule state in `Data-Pipeline/data/state/`, they download every
year again, and Open-Meteo and the IEM alert files come back with a few bytes
changed (response metadata), so `dvc.lock` changes while `features.parquet`
stays byte-identical. That is noise, not a version. Checked 2026-10-27.

The DAG writes the same files but does not update `dvc.lock`, so a DAG run is
not a version until someone runs the steps above. That holds on airflow-vm
too: a run there does not create a data version.

**Listing and comparing.**

```bash
git log --oneline -- dvc.lock     # every version, newest first
dvc diff a86e6e5 HEAD             # outputs added, deleted or modified between two versions
dvc diff                          # the workspace against HEAD's dvc.lock
```

`dvc diff` reads folder listings from the cache, so run `dvc pull` (or
`dvc fetch`) for both versions first if it reports missing cache.

**Checking out a previous version.** Only the data, keeping today's code:

```bash
git checkout <older> -- dvc.lock
dvc pull                          # or dvc checkout, when the cache has it
dvc status                        # "Data and pipelines are up to date." for that version
```

Back to the current version:

```bash
git checkout HEAD -- dvc.lock
dvc pull
```

With today's code and an older `dvc.lock`, `dvc status` may list stages whose
code changed since; that is expected. For code and data from the same commit,
check out the whole commit (`git checkout <older>`, then `dvc pull`) and return
with `git checkout main` and `dvc pull`.

- **`ERROR: '.../dvc.yaml' does not exist`.** DVC was run from the repo
  root. Run it from `Data-Pipeline/`.
- **`ingest_noaa_logan cannot start: NOAA_CDO_TOKEN not set`.** Export the
  token (team members: the runbook's [API keys in .env](local-stack.md#api-keys-in-env) fills `.env`; DVC does
  not read `.env`, so `set -a && . ../.env && set +a` first).
- **A stage you did not change reruns.** Its code changed: every stage depends
  on `pipeline_steps.py` and on the scripts it runs.
- **`ingest_static_layers` stops with `... could not be read as a vector
  layer`.** The open data portal (ArcGIS Hub) sent a short reply instead of the
  file; it happened once in a fresh rebuild (Prit, #97). Delete that file in
  `Data-Pipeline/data/raw/static/` and run `dvc repro` again. A check and retry
  in `static_layers.py` itself is later work for its owner.

Check the remote from the repo root:

```bash
dvc remote list     # gcs  gs://boston-resilience-twin-data/dvc  (default)
dvc status -c       # compares the local cache with the remote; fails without access
dvc pull            # fetch the data the current commit points to
```

Push through the helper, not bare `dvc push`, in anything automated:

```bash
python Data-Pipeline/scripts/dvc_push.py
```

It skips the push, logs one line and exits 0 when there is no access:
`dvc push skipped: no Google credentials ...` when no credentials are found,
or `dvc push skipped: these credentials have no access ...` when the bucket
refuses them (a grader's own Google account), followed by DVC's own error
line. Any other failure, such as a full disk, a network error or a push that
runs past 30 minutes, fails the run.

**In Airflow** the last task of `daily_pipeline`, `push_data`, runs the same
helper. DVC refuses to run outside a git repository, so `docker-compose.yaml`
mounts `.git` (read-only), `.dvc` and `.dvcignore` at `/opt/airflow/repo`, and
`Data-Pipeline/dvc.yaml` and `dvc.lock` (read-only, #18), so the push sends the
outputs the committed `dvc.lock` names that are in the local cache. A DAG run
adds nothing to that cache, so on airflow-vm, which has none, `push_data`
uploads nothing and logs `Everything is up to date.`
After pulling a change to those mounts, run `docker compose down`, then
`docker compose up -d --build --wait`. DVC is in the Airflow image (ADR-022),
so a change to its pins in `Data-Pipeline/requirements.txt` also needs that
rebuild. To run only the push task:

```bash
docker compose exec airflow-scheduler airflow tasks test daily_pipeline push_data
```

Inside the containers there are no Google credentials on a laptop, so it logs
`dvc push skipped: no Google credentials ...` and succeeds. On `airflow-vm`
the service account is picked up. To try a real push from a laptop, pass your
login into a one-off container:

```bash
docker compose run --rm \
  -v ~/.config/gcloud/application_default_credentials.json:/tmp/adc.json:ro \
  -e GOOGLE_APPLICATION_CREDENTIALS=/tmp/adc.json \
  airflow-scheduler airflow tasks test daily_pipeline push_data
```

- **`push_data` fails with `/opt/airflow/repo is not a git repository`.** The
  containers were started before the DVC mounts. Run `docker compose down`,
  then `docker compose up -d --build --wait`.
- **`dvc pull` fails with `Anonymous caller does not have storage.objects.get`.**
  No Application Default Credentials. Run the login above.
- **`does not have storage.objects.get` with your email.** Your account lacks
  bucket access. Ask the project 1 owner to check `team_members` in tfvars.
- **`UserWarning: ... without a quota project`** or the login's warning that it
  cannot add `boston-resilience-twin` as the quota project. Harmless: Cloud
  Storage does not need a quota project.
- **`dvc: command not found`, or `No module named dvc` from `dvc_push.py`.** Run
  `pip install -r Data-Pipeline/requirements.txt` in the Python 3.12 venv. In
  Airflow, rebuild the image (above).
