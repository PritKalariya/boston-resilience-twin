# Runbook: Airflow on the VM

## Airflow on the VM

How Airflow runs on `airflow-vm`, and why: ADR-016, with the boot provisioning and the checkout owner in ADR-029. The VM runs the same `docker-compose.yaml` as the local stack, checked out from `main` at `/opt/boston-resilience-twin` and owned by the host user `airflow` (UID 50000). Run docker commands on the VM with `sudo` and git commands as `sudo -u airflow`. Nobody joins the `docker` group: it is root-equivalent, and `sudo` keeps the operator list equal to ADR-018's. The VM's `.env` is mode 600 and owned by UID 50000, so only that user and root can read it. `sudo docker compose` runs as root and reads it; `docker compose` without `sudo` cannot, so every compose command in this runbook uses `sudo`, and the file's mode is never loosened.

The VM runs 24/7 only for the live run and for tests, and is stopped otherwise (ADR-029). Days it was stopped are caught up by the next full build (the DAG's default range): every download refetches what is new and every later step rebuilds from 2015. A date range writes a slice to data/slices/ and does not backfill. After a stop, run one full build with no `-c` ([Run the data pipeline DAG](local-stack.md#run-the-data-pipeline-dag)): `sudo docker compose exec airflow-scheduler airflow dags trigger daily_pipeline`.

### First-time setup (new or rebuilt VM only)

The VM's startup script (`Deployment/terraform/startup.sh`, set as the `startup-script` metadata key) installs Docker Engine and the compose plugin, creates the `airflow` user, clones `main` into `/opt/boston-resilience-twin`, installs the code-sync timer ("Update after a merge to main") and, last, renders `.env` from Secret Manager ("Secrets on the VM"). It runs on every boot and does nothing for a part that is already done. It does not start the stack.

1. Add the five `airflow-*` values to Secret Manager first ("Secrets on the VM", "Generating and adding values"). Without them the script stops at the `.env` step and the stack has no `.env`. Compose would then start on the dev defaults (`airflow`/`airflow`), which is why step 3 refuses to start without one.

2. After `terraform apply`, check the startup log and the code-sync timer. Every log line starts with `brt-startup:`, the `.env` line says `rendered /opt/boston-resilience-twin/.env: 11 keys`, and the last line is `brt-startup: done`. A failed timer install only logs `warning: brt-code-sync.timer is not installed`, so also check that `list-timers` shows a NEXT time, not `n/a` or `0 timers listed`. The VM's clock is UTC, so 17:00 Boston shows as `22:00:00 UTC` (`21:00:00 UTC` while daylight saving time is on):

   ```bash
   sudo journalctl -u google-startup-scripts.service --no-pager | grep brt-startup
   systemctl list-timers brt-code-sync.timer
   ```

   The script waits up to 10 minutes for apt's lock, because automatic updates hold it on first boot. A line starting `brt-startup: error:` names the problem (for a secret, its name, never its value); fix it, then rerun the script (step 4).

3. Start the stack. The command refuses to start without a non-empty `.env` (root checks it, since the file is mode 600), so a failed render cannot leave the stack running on the dev defaults:

   ```bash
   cd /opt/boston-resilience-twin && { sudo test -s .env || { echo ".env is missing or empty: not starting. Read the startup log (step 2), fix the cause, rerun the script (step 4)." >&2; false; }; } && sudo docker compose up -d --build --wait
   ```

   The first start takes about 10 minutes on an e2-medium, half of it pulling the Airflow image. It is not hung.

4. To rerun the startup script without a reboot (it renders `.env` again):

   ```bash
   sudo google_metadata_script_runner startup
   ```

   Editing `startup.sh` is an in-place Terraform update that takes effect at the next boot or with this command. A changed `.env` reaches the containers only when they are recreated: run the closing commands under "Rotation" instead of the bare command, so the stack is recreated only if `.env` was rewritten.

To update after a merge to `main`, see "Update after a merge to main" below.

The script itself never pulls (the code-sync timer it installs does, "Update after a merge to main"), never changes ownership of an existing checkout, and exits with an error rather than touch a `/opt/boston-resilience-twin` that is not a git repository. A VM made before #60 has a root-owned checkout: replace it with `terraform apply -replace=google_compute_instance.airflow` instead of repairing it by hand. The `vm_admins` sudo grants are recreated in the same apply. DVC inside a container works only from the repo root (`/opt/airflow/repo`): from inside `Data-Pipeline/` it reports "not inside of a DVC repository", because that directory is a mount point.

### Secrets on the VM (#64, ADR-034)

airflow-vm does not run on the compose dev defaults. Its Airflow and Postgres secrets, the API keys and the Slack webhook are Secret Manager secrets in project 1. The startup script reads them as `airflow-vm-sa` and renders `/opt/boston-resilience-twin/.env` on every boot. Laptops are unchanged: they keep the dev defaults and their own `.env`.

| Secret | `.env` variable | If it has no version |
|---|---|---|
| `airflow-postgres-password` | `POSTGRES_PASSWORD` | required: boot render stops |
| `airflow-admin-password` | `_AIRFLOW_WWW_USER_PASSWORD` | required |
| `airflow-jwt-secret` | `AIRFLOW__API_AUTH__JWT_SECRET` | required |
| `airflow-api-secret-key` | `AIRFLOW__API__SECRET_KEY` | required |
| `airflow-fernet-key` | `FERNET_KEY` | required |
| `noaa-cdo-token` | `NOAA_CDO_TOKEN` | optional: written empty, warning logged |
| `census-api-key` | `CENSUS_API_KEY` | optional |
| `nws-user-agent` | `NWS_USER_AGENT` | optional |
| `slack-alert-webhook` | `SLACK_ALERT_WEBHOOK` | optional |

`.env` also holds two keys that are not secrets: `AIRFLOW_UID=50000`, the owner of the checkout (50000, not `id -u`, which is 0 under `sudo`), and `BRT_EVENING_RUN='1'`, the evening run's live switch (#162, ADR-041; "The evening run" below).

**How the render works.**

- It fetches every secret first with `gcloud secrets versions access latest` (project named explicitly, trailing newlines stripped). Only then does it write.
- If a required secret cannot be read, is empty, or has a value that cannot be written safely (a single quote or line break; for the Postgres password anything but letters and digits, because it sits in a connection URL; for the Fernet key anything but one or more comma-separated 44-character keys), the existing `.env` is not touched, the log names the secret (never its value) and the script exits non-zero, so there is no `brt-startup: done`.
- A missing version on an optional secret writes `NAME=''` and logs `warning: optional secret <name> has no version`. "No version" means the read failed and `gcloud secrets versions list <name> --filter=state=ENABLED --limit=1` succeeded with no output (`airflow-vm-sa` holds `roles/secretmanager.viewer` on the four optional slots for this). A task that needs the key fails naming it (`credentials.require`). Any other failure to read an optional secret, including a failed listing or a slot that does not exist yet, stops the render like a required one, so a network blip never blanks a key.
- It writes a temp file in the same directory under `umask 077`, sets owner `50000:50000` and mode 600, and renames it over `.env`. `.env` is never edited in place.
- It never starts or restarts compose. Containers read `.env` only when they are created, so after any change run `sudo docker compose up -d --wait`.

Rerun without a reboot: `sudo google_metadata_script_runner startup`, then recreate with `cd /opt/boston-resilience-twin && sudo docker compose up -d --wait` only if `.env`'s inode changed. The closing commands under "Rotation" run both and make that check.

**Generating and adding values** (the project owner, from a laptop signed in with `gcloud auth login`; writers hold no grant on these five slots). Each value goes straight into `gcloud` and is never shown. The passwords and the JWT and API keys are hex only, because the Postgres password sits inside a connection URL:

```bash
P=boston-resilience-twin
openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add airflow-admin-password --project=$P --data-file=-
openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add airflow-postgres-password --project=$P --data-file=-
openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add airflow-jwt-secret --project=$P --data-file=-
openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add airflow-api-secret-key --project=$P --data-file=-
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" | tr -d '\n' | gcloud secrets versions add airflow-fernet-key --project=$P --data-file=-
```

The `python` line needs `cryptography` (the repo venv has it). Without it, use the Airflow image: replace `python -c ...` with `docker compose run --rm -T --no-deps airflow-scheduler python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and `tr -d '\r\n'`. Do not run the Postgres line on a VM that already has data until the migration says to ("One-time migration"): the password inside the running database must change first.

**One-time migration of the existing VM** (keeps run history; no fresh volume). Do these in order. Terraform has been applied from `main` (slots, grants, the new startup script) and all five values exist.

1. The VM is running on its old `.env`. Pause the DAGs and make sure no run is active. Between step 2 and step 4 the containers cannot open new database connections, so a run in flight would fail:

   ```bash
   cd /opt/boston-resilience-twin
   sudo docker compose exec -T airflow-scheduler airflow dags list
   sudo docker compose exec -T airflow-scheduler airflow dags pause <dag_id>          # each DAG
   sudo docker compose exec -T airflow-scheduler airflow dags list-runs <dag_id> --state running
   ```

   `list-runs` must print nothing for every DAG (also check `--state queued`).

2. Change the database user's password to the new secret. The password goes through stdin only (`printf` is a shell builtin, so it is not in any process's command line), and nothing runs if it is empty or not letters and digits (`ALTER USER ... PASSWORD ''` would remove the password):

   ```bash
   pw=$(gcloud secrets versions access latest --secret=airflow-postgres-password --project=boston-resilience-twin) &&
   case "$pw" in ''|*[!A-Za-z0-9]*) echo "airflow-postgres-password is empty or not letters and digits; stopping" >&2; false;; esac &&
   printf "ALTER USER airflow PASSWORD '%s';\n" "$pw" | sudo docker compose exec -T postgres psql -U airflow -d airflow -v ON_ERROR_STOP=1; unset pw
   ```

   It prints `ALTER ROLE`. `gcloud` on the VM runs as `airflow-vm-sa`, which reads the slot.

3. Render the new `.env`. Record the inode first, so step 4 can tell whether the render wrote a new file:

   ```bash
   before="$(sudo stat -c %i .env 2>/dev/null || echo none)"
   sudo google_metadata_script_runner startup
   ```

   The script's output ends with `rendered ... 11 keys`.

4. Recreate the containers only if `.env` was rewritten (its inode changed from `$before`); otherwise stop and read the startup output above (the closing commands under "Rotation" do steps 3 and 4 together):

   ```bash
   after="$(sudo stat -c %i .env 2>/dev/null || echo none)"
   if [ "$after" != "$before" ]; then
     sudo docker compose up -d --wait
   else
     echo ".env was not rewritten: not recreating. Read the startup output above." >&2
   fi
   ```

   Run steps 3 and 4 in the same shell session, since `$before` lives only there.

5. Reset the admin password. The compose file uses the FAB auth manager (`AIRFLOW__CORE__AUTH_MANAGER` is `FabAuthManager`), whose user lives in the metadata database and keeps its first password: `_AIRFLOW_WWW_USER_PASSWORD` only matters when the user is first created. `users reset-password` without `--password` asks for it with `getpass`, which reads two lines from stdin when there is no terminal (`-T`). Never pass the value with `--password`: that is a command-line argument. The CLI prints a harmless `Password input may be echoed` warning:

   ```bash
   pw=$(gcloud secrets versions access latest --secret=airflow-admin-password --project=boston-resilience-twin) && [ -n "$pw" ] &&
   printf '%s\n%s\n' "$pw" "$pw" | sudo docker compose exec -T airflow-scheduler airflow users reset-password --username airflow; unset pw
   ```

   It prints `User "airflow" password reset successfully`.

6. Encrypt what the database already stores with the new Fernet key. `rotate-fernet-key` only re-encrypts rows already marked encrypted, so a variable or connection saved while the key was empty (the dev defaults) stays plain text. Nothing is stored today, but check instead of assuming:

   ```bash
   sudo docker compose exec -T airflow-scheduler airflow rotate-fernet-key
   sudo docker compose exec -T postgres psql -U airflow -d airflow -At -c "select (select count(*) from variable where val is not null and is_encrypted is not true) || '|' || (select count(*) from connection where (password is not null and is_encrypted is not true) or (extra is not null and is_extra_encrypted is not true));"
   ```

   The query prints counts only, never a value: variables, then connections. Expect `0|0`. If it prints anything else, re-save the affected variables and connections so the new key encrypts them: export and import them again inside the container, with `umask 077`, the files in the container's `/tmp`, deleted as soon as the command ends (the trap runs even if a step fails). The files hold plain-text values for that short time:

   ```bash
   sudo docker compose exec -T airflow-scheduler bash -c '
     umask 077
     trap "rm -f /tmp/brt-variables.json /tmp/brt-connections.json" EXIT
     airflow variables export /tmp/brt-variables.json &&
     airflow variables import -a overwrite /tmp/brt-variables.json &&
     airflow connections export /tmp/brt-connections.json --file-format json &&
     airflow connections import --overwrite /tmp/brt-connections.json'
   ```

   Run the count query again; it must print `0|0`.

7. Unpause the DAGs you paused, then run the checks below.

**Checks** (print no secret):

```bash
# airflow/airflow must now fail: 401 (it was 201 on the dev defaults)
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8080/auth/token -H 'Content-Type: application/json' -d '{"username":"airflow","password":"airflow"}'
# the Fernet key is set: more than 40 characters (45 for one key, 90 while a rotation holds two)
sudo docker compose exec -T airflow-scheduler airflow config get-value core fernet_key | wc -c
# .env is mode 600, owned by airflow
sudo stat -c '%a %U' /opt/boston-resilience-twin/.env
```

**Rotation.** Every rotation ends with the closing commands, because containers read `.env` only when they are recreated. They record `.env`'s inode, rerun the startup script, read the inode again, and recreate the stack only if it changed. A successful render writes a temp file and renames it over `.env`, so the inode changes every time; a failed render leaves the old file, with the same inode (or `none`, on a VM with no `.env`, where recreating would start the stack on the dev defaults). The check is on the file, not on a log line, because a manual run from an SSH session may not log under `google-startup-scripts.service`:

```bash
cd /opt/boston-resilience-twin
before="$(sudo stat -c %i .env 2>/dev/null || echo none)"
sudo google_metadata_script_runner startup
after="$(sudo stat -c %i .env 2>/dev/null || echo none)"
if [ "$after" != "$before" ]; then
  sudo docker compose up -d --wait
else
  echo ".env was not rewritten (inode $before): stack not recreated. Read the startup script's output above, or the boot log: sudo journalctl -u google-startup-scripts.service --no-pager | grep brt-startup" >&2
fi
```

Then destroy the old version: disabled versions still bill, and a destroyed one cannot be read again, so check the stack first. List the versions with `gcloud secrets versions list <secret> --project=boston-resilience-twin` and run `gcloud secrets versions destroy <number> --secret=<secret> --project=boston-resilience-twin`. A leaked value is rotated the same way.

- **`airflow-postgres-password`** (DAGs paused and no active run, as in the migration step 1): add the new version first, then change the password in the database from that version, then recreate. The value is never held only in a shell variable: it is in Secret Manager before anything uses it, so a failed step is repeated from the secret.
  1. From the laptop, add the new version. `.env` does not change until the render reruns, so nothing breaks yet:

     ```bash
     openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add airflow-postgres-password --project=boston-resilience-twin --data-file=-
     ```

  2. On the VM, read it back and run `ALTER USER`: the command from migration step 2, unchanged (it refuses an empty value or one that is not letters and digits, and the password goes through stdin only).
  3. The closing commands. Until they run, the containers still hold connections made with the old password. If step 2 fails, do not run them: fix the cause and repeat step 2, which reads the same version.
  4. Destroy the old version (the closing paragraph).

- **`airflow-jwt-secret`** and **`airflow-api-secret-key`**: only with no active DAG run (the JWT secret signs the tokens running tasks use, the API secret key signs UI sessions; people log in again afterwards). Add a new version with `openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add <secret> --project=boston-resilience-twin --data-file=-`, then the closing commands.
- **`airflow-fernet-key`**: in four steps, so nothing stored is ever unreadable.
  1. Add `new,old` as the version (the first key encrypts, any listed key decrypts):

     ```bash
     old=$(gcloud secrets versions access latest --secret=airflow-fernet-key --project=boston-resilience-twin)
     new=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
     printf '%s,%s' "$new" "$old" | gcloud secrets versions add airflow-fernet-key --project=boston-resilience-twin --data-file=-
     ```

  2. The closing commands (this recreates the containers with both keys).
  3. On the VM: `sudo docker compose exec -T airflow-scheduler airflow rotate-fernet-key`.
  4. Add `new` alone: `printf '%s' "$new" | gcloud secrets versions add airflow-fernet-key --project=boston-resilience-twin --data-file=-; unset old new`, then the closing commands again. Destroy both older versions (the old key alone and `new,old`). If the laptop shell was closed since step 1, `new` is gone from the shell; recover it from the latest version, which is still `new,old` (do this before adding the new version): `new=$(gcloud secrets versions access latest --secret=airflow-fernet-key --project=boston-resilience-twin | cut -d, -f1)`.
- **`airflow-admin-password`**: add a new version (`openssl rand -hex 24 | tr -d '\n' | gcloud secrets versions add airflow-admin-password --project=boston-resilience-twin --data-file=-`), run the reset command from migration step 5 on the VM, then the closing commands (they keep `.env` equal to the secret; the admin user itself only changes through the reset command).

**Test the render on a laptop** (no root, no Docker, no cloud call): `Deployment/terraform/README.md` ("Testing the .env render") shows the stub that drives it.

### After a VM start

Nothing to do. The services use `restart: unless-stopped`, so Docker brings them back at boot, and the stack is healthy about 1 minute after the VM starts. Check with:

```bash
cd /opt/boston-resilience-twin && sudo docker compose ps
```

All four services (postgres, airflow-apiserver, airflow-scheduler, airflow-dag-processor) should show `(healthy)`.

**Stop the VM, never the containers.** Running `docker compose stop` or `down` before a VM stop marks the containers as stopped by hand, and they stay down after the next start. If that happens, run `sudo docker compose up -d --build --wait`.

**A start after 17:00 runs that evening on old code.** The code-sync timer ("Update after a merge to main") runs at 17:00 Boston and does not catch up at boot. A VM started after 17:00 runs that evening's 18:05 run on the code it last pulled. To sync first, start the service by hand; it waits if a run is already in progress:

```bash
sudo systemctl start brt-code-sync.service
```

**A start after a missed 18:05 runs that evening at once**, when `daily_pipeline` is unpaused. It publishes only if it started before midnight Boston ("A missed evening" under "The evening run").

### Open the UI (laptop)

The API server listens on the VM's `127.0.0.1:8080` only, and no firewall rule opens 8080. Open a tunnel and leave its terminal running:

```bash
gcloud compute ssh airflow-vm --zone=us-east1-b -- -N -L 18080:localhost:8080
```

Then browse to `http://localhost:18080` and log in as `airflow` with the password in the Secret Manager secret `airflow-admin-password` (ADR-034). Read it on the VM, where `gcloud` runs as `airflow-vm-sa`: `gcloud secrets versions access latest --secret=airflow-admin-password --project=boston-resilience-twin`. Team members hold no grant on that slot, but this is not limited to people with sudo: any process on the VM, container tasks included, can get `airflow-vm-sa`'s token from the metadata server and read the slot. That adds no new exposure, since those processes can already read every slot `airflow-vm-sa` can, and the same values are in `.env`. Port 18080 avoids your local stack's 8080. Ctrl+C closes the tunnel. Health without a browser: `curl -s http://localhost:18080/api/v2/monitor/health`.

### Update after a merge to main

The VM updates itself at 17:00 Boston, so every step ends before the 18:05 evening run (ADR-040, ADR-048):
- **The timer.** `brt-code-sync.timer`, which the startup script installs, runs `Data-Pipeline/scripts/code_sync.py` with `python3 -B`.
- **Time limits.** The build may take 25 minutes and the recreate (`up -d --wait`) 10; every other command may take 2. With every step at its limit, the sync still ends by 17:59:10. A recreate takes 3 to 4 minutes on the VM, since `--wait` waits for `airflow-init` and every health check, and the scheduler starts only once the API server is healthy. It ran past the old 5-minute limit on 2026-12-01, the first after three weeks stopped, and on 2026-12-04, right after a build (ADR-048).
- **What it does.** It pulls `main` and rebuilds the stack only when one of the inputs listed below changed. Every failure alerts, in the journal and, once the webhook secret has a version, in Slack.
- **It never changes code under a run.** While a `daily_pipeline` run is queued or in progress, it waits for the next 17:00.
- **A build never stops a run.** It builds the image before it recreates the containers.
- **A rebuild that waited or failed is retried.** It records the commit the stack was last built from (`/var/lib/brt-code-sync/built`), so that rebuild is tried again, and alerted again, at every 17:00 until it goes through.
- **With no record, it rebuilds everything.** On the first sync, or with a lost or damaged record, it rebuilds and recreates every container, Postgres included, since nothing says what the image was built from. If the record cannot be written (a full disk), the alert says so, and every 17:00 does this again until it can.
- **A rebuild by hand is picked up as a cached one** at the next 17:00.
- **A recreate that fails, or does not finish in 10 minutes, after a good build.** The alert names the command as the sync ran it, as root from the clone: `docker compose up -d --wait`, with `--force-recreate` when it was a recreate. The image is built, but the stack may be half recreated. A recreate cut off before the API server is healthy can leave the scheduler not running, and then nothing runs at 18:05, so do these steps before then.
  1. See what runs: `cd /opt/boston-resilience-twin && sudo docker compose ps`.
  2. Run the two `list-runs` checks under "By hand" below; both must print `No data found`. They run inside the scheduler, so they fail when it is down. If `cd /opt/boston-resilience-twin && sudo docker compose ps --status running --quiet airflow-scheduler` prints nothing, the scheduler is down and no task is running (LocalExecutor runs tasks in the scheduler, ADR-016), so skip them.
  3. Rerun the command in full, without `--build`: `cd /opt/boston-resilience-twin && sudo docker compose up -d --wait`, adding `--force-recreate` when the alert has it.

  The record still names the old build, so the next 17:00 plans the same rebuild, finds the image cached and writes the record.

Check the timer (its NEXT time is in UTC) and the last run, or run it now instead of waiting:

```bash
systemctl list-timers brt-code-sync.timer
sudo journalctl -u brt-code-sync.service -n 20 --no-pager
sudo systemctl start brt-code-sync.service
```

By hand, the same two steps. **Unlike the timer, they do not wait for a run, and they swap the code under one.** First check that both of these print `No data found`:

```bash
cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline --state running
cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline --state queued
```

```bash
sudo -u airflow git -C /opt/boston-resilience-twin pull --ff-only
cd /opt/boston-resilience-twin && sudo docker compose up -d --build --wait
```

`Data-Pipeline/` is mounted as a directory (ADR-029), so the containers see the pulled files at once.

The second line is needed only when one of these changed (the rebuild triggers code_sync.py uses):
- `docker-compose.yaml`;
- `airflow.Dockerfile` or `airflow.Dockerfile.dockerignore`;
- a file the Dockerfile copies (today `Data-Pipeline/requirements.txt`), or any `requirements*` file;
- `.dvcignore`. It is still a single-file mount, and `up -d` keeps a container whose settings did not change, so after a `.dvcignore` change add `--force-recreate`.

The rebuild reads the `.env` the startup script rendered. The VM runs `main` only. Test branches on your laptop.

### The evening run (#162, ADR-041)

`.env` holds `BRT_EVENING_RUN='1'`, which the startup script renders. It is the evening run's live switch, and only airflow-vm has it. The dag processor reads it when it parses `daily_pipeline` and picks the schedule then, so check the schedule itself:

```bash
cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags details daily_pipeline | grep -E 'timetable_(summary|description)'
```

With the switch it prints these two rows (the table pads them with spaces):

```text
timetable_summary               | 5 18 * * *
timetable_description           | At 18:05
```

Without it, they read `None` and `Never, external triggers only`. The dag processor parses the DAG again within about a minute of a recreate, so check again after a minute. If the rows still say `Never`, `cd /opt/boston-resilience-twin && sudo docker compose exec airflow-dag-processor printenv BRT_EVENING_RUN` prints `1` only when the dag processor has the switch.

**Turning it on, once.** The switch needs two things on the VM, and a recreate after both:
- the `docker-compose.yaml` that passes it into the containers, which the first 17:00 code sync after the merge pulls, before it recreates the stack;
- a `.env` that has it. A VM that is running at the Terraform apply does not rerun its startup script; a VM that is stopped then renders `.env` at its next boot.

So after the merge and the apply:
1. Only if the VM was running at the apply: with no `daily_pipeline` run queued or running, run the closing commands under "Rotation". They rerun the startup script and recreate the stack if `.env` was rewritten, and a recreate kills a task that is running. Both of these must print `No data found` first:

   ```bash
   cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline --state running
   cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline --state queued
   ```

2. Before that 17:00 sync, pause `daily_pipeline` (pausing a paused DAG changes nothing). The sync's recreate gives it the 18:05 schedule, and an unpaused DAG would then start the previous evening's run at once (step 4):

   ```bash
   cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags pause daily_pipeline
   ```

3. Once step 1, when needed, and that 17:00 sync have both run, run the check above. It prints the 18:05 rows.
4. Unpause each DAG after its own time that day ("Run a DAG from the CLI" below). With catchup off, Airflow 3.3.2 starts the newest tick a DAG missed as soon as it is unpaused (`airflow/timetables/trigger.py`, lines 97 to 106):
   - **`daily_pipeline` from 18:05 to midnight Boston.** It starts that evening's run at once. Unpaused earlier, it starts the previous evening's run if it missed it. That run publishes nothing, since it started after midnight, but it is still a full build: it delays the 18:05 run (`max_active_runs` is 1), and if it is still going at 17:00, the code sync waits until the next 17:00 and alerts.
   - **`forecast_check` after 20:00.** Unpaused earlier, it runs the previous evening's check if it missed it: it looks for today's forecast file and alerts when there is none.

   Before each unpause, check the run it would start. `daily_pipeline` must show that evening's 18:05 and `forecast_check` that evening's 20:00. Both print UTC: in winter 23:05, and 01:00 the next day; in summer 22:05, and 00:00 the next day.

   ```bash
   cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags next-execution daily_pipeline --field run_after
   cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags next-execution forecast_check --field run_after
   ```

**Turning it off.** The switch has no off value. Pause both DAGs, since `forecast_check` would otherwise alert every night:

```bash
cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags pause daily_pipeline
cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags pause forecast_check
```

To turn it back on, unpause them as in step 4 of "Turning it on": `daily_pipeline` from 18:05 to midnight Boston, `forecast_check` after 20:00.

Do not trigger `daily_pipeline` while it is paused. Airflow 3.3.2 starts a queued run only for an unpaused DAG (`models/dagrun.py`, line 725), so the run stays `queued`, and a queued run makes the 17:00 code sync wait and alert every night (ADR-040). A trigger runs only while `daily_pipeline` is unpaused; then, with the switch at `1`, a trigger from 18:00 to midnight Boston publishes that evening's forecast. Removing the switch takes a PR that drops it from `startup.sh`, an apply, and then the closing commands under "Rotation". Stopping the VM ([Stop the VM when idle](project-1-terraform.md#stop-the-vm-when-idle)) also stops the evening run.

- **Schedules.** With the switch, `daily_pipeline` runs at 18:05 Boston. Without it, it is triggered by hand. `forecast_check` runs at 20:00 wherever it is unpaused, and it fails when the switch is missing, so a VM whose containers lack the switch alerts instead of going quiet. Keep it paused on a laptop.
- **What an evening run adds.** After `validate_processed` and `forecast_rows` come:
  - `write_manifest`, which writes `manifests/<as_of>.json`;
  - `score_forecast`, which calls `brt-model`'s `/predict` and writes `forecasts/<forecast_date>.parquet`;
  - `evening_summary`, which posts one Slack message;
  - `evening_brief`, beside the summary, which asks `brt-agent` for the brief of tomorrow's forecast and posts it to Slack under "Daily brief" (#173, ADR-044);
  - `write_history`, beside the scoring, which counts the labels the manifest names into `forecasts/history.json`, the map page's History tab (`history/v1`, #239).

  They do not wait for `push_data` or the reports, so a failed report does not stop the forecast. Each skips outside the full build's evening run, and in one that started at or after midnight Boston ("A missed evening"). On the VM a lost bucket fails `push_data` instead of skipping.
- **Alerts.**
  - A failed task alerts Slack.
  - A brief that is not published fails `evening_brief`, and the alert names `brt-agent`'s status and failures; the forecast is already published and stays as it is. `Data-Pipeline/data/forecast/<as_of>/brief_calls.json` counts the evening's Gemini calls: at most 10, and 3 a request (`Data-Pipeline/config/evening_run.csv`, ADR-044 decision 8). To ask again, clear `evening_brief` alone. It asks for what is left of the 10, and with none left it fails without calling. When the alert says the count file is not one the task wrote, read the file before you delete it: deleting it resets the evening's count. A brief that Slack refuses is only a warning, since it is stored at `forecasts/<forecast_date>.brief.json`.
  - A history file that cannot be built or written fails `write_history` alone; the forecast, the summary and the brief stand. The alert names why: labels that are not the file the manifest names, a day without all 24 neighborhoods, a file that breaks its contract, or a lost bucket. To write it again, clear `write_history` alone before midnight Boston, or write it by hand ("The history file by hand" below); otherwise the next evening's run writes it from that evening's labels. It never replaces a file that names a newer evening, and logs `kept the newer` instead.
  - At 20:00, `forecast_check` fails, and so alerts, when tomorrow's forecast file is not in the bucket. When tonight's run is still queued or running, the alert says so: let it end before you rerun the evening.
  - A summary that Slack refuses is only a warning in the task log, since the forecast is already published.
- **A missed evening.** A VM that is off at 18:05 starts that evening's run as soon as its scheduler is up, when `daily_pipeline` is unpaused: Airflow starts the newest tick it missed, and only that one, since catchup is off (ADR-048).
  - Started before midnight Boston, the run publishes that evening's forecast, late.
  - Started at or after midnight, its evening tasks skip with a log line naming the run's start, so nothing is published. The full build still runs and pushes the data.

  A manual trigger before midnight is that evening's run too; after midnight it publishes nothing.
- **A rerun.** Clearing a task of a run that has ended starts the run again, and the midnight rule applies to that new start, so rerun a failed evening before midnight Boston. Clearing a task while the run is still going keeps the run's start (Airflow 3.3.2, `clear_task_instances` in `models/taskinstance.py`).
- **The history file by hand** (#239). This writes `forecasts/history.json` from the newest evening's manifest on disk, with `write_history`'s checks; `--as-of <YYYY-MM-DD>` picks another evening. Use it once after the merge that adds `write_history`, once the code sync has pulled it (`sudo systemctl start brt-code-sync.service` above, for a merge after 17:00), so the History tab has its file before the next 18:05; or after a `write_history` that failed past midnight. Run it only when the two `list-runs` checks under "Update after a merge to main" print `No data found`, so no run is rewriting the labels:

  ```bash
  cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler python /opt/airflow/repo/Data-Pipeline/scripts/history_file.py
  ```

  It prints one JSON line: the file's URI, its `first` and `last` days, the label rows read, the days written, and `"written": true`. `"written": false` means the bucket's file already names a newer evening, which it keeps. An error names what does not match, such as labels that are no longer the file the manifest names, and writes nothing.
- **Read an evening's outputs.** On the VM, where `gcloud` runs as `airflow-vm-sa`, read the runs, each task's state in one run, the forecast files, the newest manifest and the history file's evening, data version and days. An evening's run id is `scheduled__<as_of>T23:05:00+00:00` in winter (`T22:05` in summer).

  ```bash
  cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow dags list-runs daily_pipeline
  cd /opt/boston-resilience-twin && sudo docker compose exec airflow-scheduler airflow tasks states-for-dag-run daily_pipeline <run_id>
  gcloud storage ls gs://boston-resilience-twin-data/forecasts/
  gcloud storage cat gs://boston-resilience-twin-data/manifests/latest.json | python3 -m json.tool
  gcloud storage cat gs://boston-resilience-twin-data/forecasts/history.json | python3 -c 'import json, sys; d = json.load(sys.stdin); print(d["as_of"], d["data_version"], d["first"], d["last"], len(d["days"]))'
  ```

  The history file's `as_of` and `data_version` match `latest.json`'s evening and the forecast's `data_version` when that evening's `write_history` succeeded.

  Anyone can read a forecast's rows from `brt-web` (its URL is in `terraform output serving_service_urls`, `Deployment/terraform-project2`). A 404 means there is no forecast for that date.

  ```bash
  curl -s https://brt-web-fd5hb7c3ia-ue.a.run.app/forecasts/<forecast_date>
  ```

  On 2026-12-06 at 15:19 Boston, before that evening's run:
  - `list-runs` showed the two evening runs, `scheduled__2026-12-04T23:05:00+00:00` and `scheduled__2026-12-05T23:05:00+00:00`, both `success`;
  - `states-for-dag-run` for the second showed `write_manifest`, `score_forecast` and `evening_summary` as `success`;
  - `gcloud storage ls` listed `forecasts/2026-12-05.parquet` and `forecasts/2026-12-06.parquet`;
  - `latest.json` named `"as_of": "2026-12-05"` and that run as its `dag_run_id`;
  - `curl` for `2026-12-06` returned the 24 rows, each with `"data_version": "sha256:8d75704b4e309a6276d87fd44d2ce5dee63679ec06e9f23fdb86a2a66200c337"`. For `2026-12-07` it returned `{"detail":"no forecast for 2026-12-07"}` with a 404, since that evening's run had not started.

### Run a DAG from the CLI

```bash
cd /opt/boston-resilience-twin
sudo docker compose exec airflow-scheduler airflow dags unpause <dag_id>
sudo docker compose exec airflow-scheduler airflow dags trigger <dag_id>
sudo docker compose exec airflow-scheduler airflow dags list-runs <dag_id>
```

New DAGs start paused (`DAGS_ARE_PAUSED_AT_CREATION`), and a run triggered on a paused DAG stays `queued`.

A full build of `daily_pipeline` on a fresh airflow-vm (e2-medium, empty `Data-Pipeline/data/`, `main` at `1a46550`, started 2026-11-07 01:59 UTC) takes about 34 minutes: 4.5 to download everything (1.7 GB of 311 files), 7 for `validate_raw`, 5.5 for the 12 legacy years, 2 for merging, combining, `spatial_join` and `daily_counts`, 7 for labels, features and `validate_processed`, 7.5 for statistics and bias slicing, and under 1 for `push_data`. A second full build right after takes about 26 minutes, since the downloads skip what is settled, and writes byte-identical outputs to `interim/` and `processed/` (#39). Memory is tightest while `schema_and_statistics` and `bias_slicing` run together: 42 MB available at the low point of the first build, with no task killed.

These times predate #107. A first build now also fetches the alert bulletins (1,134 on 2026-11-11) ("Alert history" in [Weather and tide downloads](data-pipeline.md#weather-and-tide-downloads)), about 20 minutes by that estimate (timed on the VM below). The downloads run side by side before `validate_raw`, so `ingest_alert_history` becomes the longest of them, and a first build should take about 15 minutes more, roughly 50 in all. A second build fetches only new bulletins, so its time should not change.

Timed on the VM in the evening runs of #162. Each started from the `Data-Pipeline/data/` that earlier builds left, so the 311 downloads skipped what was settled:
- `scheduled__2026-12-04T23:05:00+00:00`, the first to fetch the bulletins: 54 min 20 s, from 23:06:33 to 00:00:53 UTC, with the forecast published at 23:52:25 (18:52 Boston). `ingest_alert_history`'s first try failed after 15 s on a connection reset, and its retry, about 7 minutes later, fetched the bulletins in 14 min 10 s.
- `scheduled__2026-12-05T23:05:00+00:00`: 32 min 07 s, from 23:05:00 to 23:37:07 UTC, with the forecast published at 23:28:48 (18:28 Boston). `ingest_alert_history` fetched only the new bulletins, in 7 s.

In both, `validate_processed` and `forecast_rows` ran side by side, and `write_manifest`, which waits for both, started when the longer one ended. Since ADR-048 they share the `heavy_memory` pool and run one after the other, so the forecast lands later by the shorter one's run time. On both evenings that was `validate_processed`: 5 min 42 s on 2026-12-04 and 3 min 54 s on 2026-12-05, against 8 min 17 s and 5 min 07 s for `forecast_rows`.

### Troubleshooting

- **Triggerer shows red in the UI's health panel.** Expected: the stack has no triggerer service (ADR-016).
- **SSH stalls after "Server accepts key".** Your laptop's ssh-agent has the key but it is locked. Run `ssh-add ~/.ssh/google_compute_engine` on the laptop, then retry.
- **A task is OOM-killed or the scheduler restarts.** With the stack idle, the VM has about 2.5 GB free and no swap. Check `sudo docker inspect -f '{{.Name}} restarts={{.RestartCount}} oom={{.State.OOMKilled}}' $(sudo docker compose ps -aq)` and `free -m`.
- **`gcloud compute ssh` offers to create an SSH key.** You ran it on the VM itself. The prompt shows where you are: `@airflow-vm` is the VM.

### Memory budget on airflow-vm

The budget and its reasons: ADR-031 (it amends ADR-016's parallelism note by reference). Measured in run `mem-baseline-20261110` on airflow-vm (e2-medium, us-east1-b) at main `e200b8c`: a full build from 2026-11-10 01:59:37 to 02:25:16 UTC (25 min 39 s).

**The budget.** Limits are set per service in `docker-compose.yaml`, so laptops get them too:

| Service | Setting |
|---|---|
| airflow-scheduler | `mem_limit: 2560m` (tasks run here) |
| airflow-dag-processor | `mem_limit: 640m` |
| airflow-apiserver | `mem_limit: 512m` |
| airflow-init | `mem_limit: 768m` |
| postgres | no limit; `oom_score_adj: -500`, so the kernel kills a task before the database |

`AIRFLOW__CORE__PARALLELISM` stays 4. Six tasks share the one-slot pool `heavy_memory`, named in the constant `HEAVY_MEMORY_TASKS` in `daily_pipeline.py`: `ingest_alert_history`, `ingest_static_layers`, `schema_and_statistics`, `bias_slicing` and, since #162, `forecast_rows` (ADR-041) and `validate_processed` (ADR-048). When several are ready at once, Airflow runs the one with the highest priority weight, by default one plus the number of tasks downstream. In an evening run that is `validate_processed`, then `forecast_rows`, then the two reports, so the forecast never waits for the reports. `airflow-init` creates the pool on every start (`airflow pools set` updates an existing pool). With the pool, then holding the first four, run 2 took 25 min 00 s, 39 s faster than the baseline, because the heavy tasks no longer contend.

If the pool does not exist, the scheduler does not run the tasks that name it: it logs `Tasks using non-existent pool 'heavy_memory' will not be scheduled` (Airflow 3.3.2, `jobs/scheduler_job_runner.py`, line 788), and the run waits without failing. Fix: `docker compose run --rm airflow-init`.

Baseline lows, before the pool and the limits (MiB available, 3908 MiB host, no swap):

| Stage | Low |
|---|---|
| ingest, 4 downloads in parallel | 509 |
| validate_raw | 1807 |
| legacy parse, 4-wide | 1074 |
| merge, combine, join, counts | 623 (combine_311) |
| labels and features | 1726 |
| validate_processed | 723 |
| schema_and_statistics and bias_slicing overlapping (before the pool) | 81 |
| bias_slicing alone | 1514 |
| push_data | 2211 |

Container peaks before the limits (`memory.peak`, includes page cache): scheduler 2805 MiB, dag-processor 446, apiserver 380, postgres 89. With the limits in place, the scheduler's `memory.peak` reads about its limit once page cache fills, so judge it by the anonymous peak. With the pool and the limits (run `mem-20261110`, `ba08086`, 2026-11-10): host low 463 MiB (485 MB) for about 3 s during `combine_311` alone, 15 MB short of the 500 MB target and accepted (ADR-031); scheduler anonymous peak 2219 MiB; `oom_kill 0` in every container; 1.58 s stalled for memory. The `combine_311` window varies by about 160 MiB between runs (623 MiB in the baseline).

The evening runs of #162, measured with the sampler below from 17:45 Boston, without its recreate. The Airflow containers had run since that day's 17:00 sync recreated them, so their `memory.peak` and counters also cover the sync:
- `scheduled__2026-12-04T23:05:00+00:00`: host low 340 MiB at 23:44:40 UTC, while `validate_processed` and `forecast_rows` ran side by side (1790 and 464 MiB RSS). Scheduler anonymous peak 2391 MiB, 169 under its limit, so flagged. `oom_kill 0` in every container; 5.5 s stalled for memory. The low was under 450 MiB, so the next evening re-ran it.
- `scheduled__2026-12-05T23:05:00+00:00`, the re-run: host low 319 MiB at 23:24:21 UTC, again while `validate_processed` and `forecast_rows` ran side by side (1810 and 481 MiB RSS). Scheduler anonymous peak 2370 MiB, 190 under its limit, so flagged. `oom_kill 0` in every container; 4.7 s stalled for memory. The re-run confirmed the low, so `validate_processed` joined the pool (ADR-048). Alone, it had a 723 MiB low in the baseline (the table above).

**When to re-measure.** A service or DAG joins the VM, a task becomes heavy (it needs about 1 GiB or more), or a check below fails. A new heavy task also joins the pool and its constant.

**Pass rule.** All of these:

- a host low of at least 450 MiB available (the target is 500 MB; run 2 measured 463 MiB, accepted short of target in ADR-031)
- the scheduler's anonymous peak below its 2560m limit (flag it if it is within 250 MiB)
- `oom_kill 0` in every container
- the scheduler's `memory.pressure` full total under 10 s for the build

A single low under 450 MiB is re-run once before it counts, because the `combine_311` window varied by about 160 MiB between runs.

`docker inspect`'s `OOMKilled` reports only a container's main process. A task killed inside the scheduler shows up only as `oom_kill` in the scheduler's `memory.events`.

**How to re-measure.** On the VM, from `/opt/boston-resilience-twin`. Start from freshly created containers, so `memory.peak`, `memory.events` and `memory.pressure` cover this build only:

```bash
sudo docker compose up -d --force-recreate --wait
```

Start the sampler. Every 1 s it logs host available memory and the scheduler's anonymous memory, plus the top processes when available memory is low. Every ~5 s it logs each container. Times are UTC.

```bash
cat > /tmp/memsample.sh <<'EOF'
#!/bin/bash
S=/sys/fs/cgroup/system.slice/docker-$(docker inspect -f '{{.Id}}' boston-resilience-twin-airflow-scheduler-1).scope
( while true; do
    a=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
    n=$(awk '/^anon / {print int($2/1048576)}' "$S/memory.stat")
    echo "$(date -u +%T) avail=$a sched_anon=$n"
    if [ "$a" -lt 1500 ]; then
      echo "$(date -u +%T) top $(ps -eo rss=,args= --sort=-rss | head -5 | awk '{printf "%dMiB:%s | ", $1/1024, substr($0, index($0,$2), 60)}')"
    fi
    sleep 1
  done ) &
while true; do
  echo "$(date -u +%T) $(docker stats --no-stream --format '{{.Name}}={{.MemUsage}}' \
    | sed -e 's/boston-resilience-twin-//' -e 's/-1=/=/' -e 's| / .*||' | tr '\n' ' ')"
  sleep 3
done
EOF
chmod +x /tmp/memsample.sh
sudo nohup /tmp/memsample.sh > /tmp/mem.log 2>&1 &
```

Trigger a full build:

```bash
sudo docker compose exec -T airflow-scheduler airflow dags unpause daily_pipeline
sudo docker compose exec -T airflow-scheduler airflow dags trigger daily_pipeline -r mem-<yyyymmdd>
```

When every task shows success: stop the sampler, keep its log, then read the host low, the scheduler's anonymous peak, each container's counters, and the task timeline that pins which tasks were running at the low:

```bash
sudo pkill -f memsample.sh
cp /tmp/mem.log ~/                  # /tmp is cleared on every boot
grep -o '^[0-9:]* avail=[0-9]*' ~/mem.log | sort -t= -k2 -n | head -5
grep -o 'sched_anon=[0-9]*' ~/mem.log | cut -d= -f2 | sort -n | tail -1
for c in $(sudo docker compose ps -q); do
  s=/sys/fs/cgroup/system.slice/docker-$(sudo docker inspect -f '{{.Id}}' $c).scope
  echo "$(sudo docker inspect -f '{{.Name}}' $c) peak=$(( $(cat $s/memory.peak) / 1048576 ))MiB $(grep -E '^(max|oom_kill) ' $s/memory.events | tr '\n' ' ')stall_full_us=$(awk '/^full/ {sub("total=","",$5); print $5}' $s/memory.pressure)"
done
sudo docker compose exec -T airflow-scheduler airflow tasks states-for-dag-run daily_pipeline mem-<yyyymmdd> \
  | awk -F'|' 'NR>2 && $4 ~ /[a-z]/ {gsub(/ /,"",$3); gsub(/ /,"",$5); gsub(/ /,"",$6); gsub(/ /,"",$7); print substr($5,12,8), substr($6,12,8), $3, $7}' | sort
```

`memory.peak` resets when a container restarts, so read it before any restart (`docker compose up`, `down` or a VM stop). Stop the VM afterwards (ADR-029):

```bash
gcloud compute instances stop airflow-vm --zone=us-east1-b
```
