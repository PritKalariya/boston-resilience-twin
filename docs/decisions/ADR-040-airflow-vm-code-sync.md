# ADR-040: airflow-vm syncs main at 17:00 and rebuilds the Airflow stack only when its inputs changed

- Status: accepted; amends ADR-029 (the startup script installs a timer that pulls `main` and runs compose) and ADR-034 (a root service on the host also reads `.env`, for the Slack webhook); amended by ADR-048 (the build's limit is 25 minutes and the recreate's 10, timed on the VM)
- Date: 2026-11-29
- Owner: Pu1ni2
- Phase: deploy

## Context

The evening run (#162) will run `daily_pipeline` on airflow-vm at 18:05 Boston, on the schedule that part 2 of #162 sets. Until now the VM's checkout changed only when someone with sudo pulled by hand. A merge to `main` reached the evening run only if a person remembered, and a merge that changed the Airflow image's inputs also needed a rebuild by hand.

These facts shape the decision:
- **ADR-029.** The startup script runs as root on every boot, and it never pulls or runs `docker compose up`. `Data-Pipeline/` is a directory mount, so a pull reaches the containers at once. `.dvcignore` is a single-file mount, bound by inode, so a change to it reaches a container only when the container is recreated.
- **ADR-016.** Recreating the scheduler kills its running tasks (LocalExecutor).
- **ADR-034.** `.env` is rendered from Secret Manager at every boot, and containers read it only when they are created.
- **The image may be stale.** Since Nov 1, `main` changed `Data-Pipeline/requirements.txt` four times and `airflow.Dockerfile` once (review of #200). So the image running on the VM cannot be assumed to match the checkout.
- **Who already has root.** ADR-018 gives sudo to the owner and Srikar. Under ADR-015, anyone with `compute.instanceAdmin.v1` can already run a script as root through instance metadata.

## Decision

1. **A timer.**
   - `startup.sh` installs `brt-code-sync.service` and `brt-code-sync.timer` after the clone and before the `.env` render. A failed install is logged and does not stop the render.
   - The timer starts the service every day at **17:00 America/New_York**, with `Persistent=false`.
   - Starting at 17:00, every step of the sync at its time limit still ends before 18:00, ahead of the 18:05 run.
2. **The service** runs as root, with the host's python3 and the standard library only:

   `/usr/bin/python3 -B Data-Pipeline/scripts/code_sync.py --repo /opt/boston-resilience-twin --state-dir /var/lib/brt-code-sync`

   - `-B` keeps root from writing bytecode into the airflow-owned clone.
   - systemd creates the state folder (`StateDirectory=brt-code-sync`).
   - `TimeoutStartSec=60min` is the backstop.
3. **The sync, in order:**
   1. **Branch check.** The checkout must be on `main`.
   2. **Wait for a run.** If a `daily_pipeline` run is queued or in progress, the whole sync waits for the next 17:00, with an alert. A queued run counts, since it starts on its own. If the scheduler is down, nothing is running and the sync goes on. If the runs cannot be read, the sync waits.
   3. **Pull.** `git pull --ff-only origin main`, as `airflow`. A pull that cannot fast-forward changes nothing.
   4. **Plan** from the commit the stack was last built from, kept in `/var/lib/brt-code-sync/built`:
      - a change to `docker-compose.yaml`, `airflow.Dockerfile`, `airflow.Dockerfile.dockerignore`, a file the Dockerfile copies, or any `requirements*` file: rebuild;
      - a change to `.dvcignore`: rebuild, and recreate every container;
      - any other change: nothing, since the directory mount shows it at once;
      - no record (the first sync, or a record that is lost or damaged), or a record that git does not know: rebuild, and recreate every container.
   5. **Rebuild, in two commands, so no run is killed:**
      - `docker compose build`, up to 30 minutes, while the old containers keep running;
      - then the run check again;
      - then `docker compose up -d --wait`, up to 5 minutes, with `--force-recreate` for `.dvcignore` or for a missing or unknown record.

      A run that started during the build postpones the recreate to the next 17:00. `.env` must exist and not be empty (ADR-034). A good rebuild is followed by `docker image prune -f`.

      Note (2026-12-05): ADR-048 sets the build's limit to 25 minutes and the recreate's to 10, so the longest sync still ends before 18:00.
   6. **Record.** The record moves to the new commit only after a good rebuild, or when nothing needed one. So a rebuild that waited or failed is planned, and alerted, again at every 17:00 until it goes through.
4. **Alerts.**
   - Every failure goes to the journal (`journalctl -u brt-code-sync.service`): a step that fails, any other error ("failed unexpectedly"), and a record that cannot be written. That last one exits 0, since the sync's work stands, and its alert says what the next sync does without the record (Consequences).
   - The same alert goes to Slack only once two things are true: the `slack-alert-webhook` secret has a version, and the boot render has written `SLACK_ALERT_WEBHOOK` into `.env`.
   - The service reads the webhook from `.env` as root and never logs it.
5. **Trust.** What runs as root on airflow-vm is whatever `main` holds at 17:00.
   - For everyone except the repo owner, branch protection on `main` (a reviewed PR) is the boundary.
   - `enforce_admins` is off, so the owner can push to `main` without a PR. The owner already has root on the VM (ADR-018), so no one gains a privilege they did not have.

## Alternatives considered
| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| **A 17:00 timer that pulls, and rebuilds only when the stack's inputs changed (chosen)** | $0; a rebuild only after a merge that needs one | A script, two units, tests | A sync that cannot run alerts and retries the next evening; the evening run uses the last good checkout and image |
| Pull and rebuild by hand after each merge | $0 | None up front | A forgotten pull runs old code at 18:05; a missed rebuild runs new code on an old image |
| A GitHub Actions job that deploys over SSH | $0 | An SSH key or IAP tunnel, plus a CI secret | A root credential for the VM sits in CI, and the job fails whenever the VM is stopped |
| Pull in `startup.sh`, at boot | $0 | Low | The VM rarely reboots during the live run, so a merge waits for a restart; ADR-029 keeps the boot script to provisioning |
| Rebuild at every sync, whatever changed | $0, but a cached build and a compose pass before every evening run, even when nothing changed | Lower: no record and no plan | As the chosen option: a failed build alerts, and the next evening tries again |
| `Persistent=true`, or a sync at boot, so a VM started after 17:00 still syncs | $0 | Low | The sync starts whenever the VM boots, which can be just before or during the 18:05 run, and a rebuild's build then shares the e2-medium's memory with the run; the runbook's manual start lets an operator pick the moment instead |

## Consequences

- **ADR-029.** "It does not ... run `docker compose up`" and the runbook's "never pulls" now hold for the startup script only. The timer it installs pulls `main` and runs compose.
- **ADR-034.** "It never starts or restarts compose" still holds for the render. The timer runs compose only when the stack's inputs change on `main`, never because `.env` changed, so a changed secret still needs the runbook's recreate. A root service on the host now also reads `.env`, for the webhook.
- **The first sync after the apply rebuilds and recreates every container,** Postgres included, because there is no record yet.
- **A record that cannot be written repeats the rebuild.** The sync alerts and exits 0, and the record stays as it was. With no record, every 17:00 then rebuilds and recreates every container, Postgres included, until the record can be written (a full disk, or a broken `/var/lib/brt-code-sync`). With an older one, the next sync plans from it.
- **Manual changes can still hit a run.** An operator's manual pull or rebuild can still swap the code under a run, so the runbook says to check for a running or queued run first.
- **A late start runs old code.** A VM started after 17:00 runs that evening on the code it last pulled, unless an operator starts the service by hand.
- **One limit is untimed.** The 5-minute limit on `up -d --wait` has not been timed on the VM. If it is too short, the cost is one false alert and a retry the next evening that changes nothing.

  Note (2026-12-05): timed on the VM in #162 part 3. The recreate ran past 5 minutes on 2026-12-01, the first after three weeks stopped, and on 2026-12-04, right after a build, and a kill before compose starts the scheduler can leave it not running. ADR-048 sets 10 minutes for the recreate and 25 for the build.

## Revisit when

- The evening run moves from 18:05, or a step's time limit changes so that the sync could end after the run starts.
- `enforce_admins` is turned on, or someone without root gains a way to push to `main` without a PR.
- The stack gains another single-file mount or another image input.
- A second VM runs the stack.
