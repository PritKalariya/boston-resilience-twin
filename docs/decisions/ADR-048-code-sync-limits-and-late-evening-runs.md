# ADR-048: After the first live evenings: the code sync's time limits, evening runs that start after midnight, and `validate_processed` in the memory pool

- Status: accepted; amends ADR-040 (the build's limit is 25 minutes and the recreate's 10), ADR-041 (a run that starts at or after midnight Boston on the forecast day publishes nothing) and ADR-031 (`validate_processed` joins `heavy_memory`)
- Date: 2026-12-05
- Owner: Pu1ni2
- Phase: deploy

## Context

#162 part 3 turned the evening run on, on airflow-vm (e2-medium), on 2026-12-04. Two decisions made before that did not hold on the VM, and one question was left to the first live evenings.

**The recreate's time limit (ADR-040).** The code sync gives `docker compose build` 30 minutes and `docker compose up -d --wait` 5, and ADR-040's consequences call the 5 untimed. Timed on airflow-vm:

| When (UTC) | What | `up -d --wait` |
|---|---|---|
| 2026-12-01 | The first forced recreate after three weeks stopped | Past 5 minutes; with the image cached, the rerun took 3 min 46 s |
| 2026-12-04, 21:13 | The runbook's "Rotation" closing commands, after the webhook secret's version 2 | 203 s |
| 2026-12-04, 22:04 | The 17:00 sync, right after it built `54125aa..b9aae07`, which changed `Data-Pipeline/requirements.txt` | Killed at the 5-minute limit, at 22:09:22 |
| 2026-12-05, 01:20 | A forced recreate with no run active | 198 s |
| 2026-12-05, 22:01 | The 17:00 sync, retrying the rebuild from `54125aa`, now to `1b00fdf`, with the image cached | About 195 s: `airflow-init` started at 22:01:00 and the scheduler at 22:03:31, and the sync ended at 22:04:14 |

- `--wait` waits for `airflow-init` (59 s in the last one, 129 s right after the build), then for each health check. Compose starts the scheduler only once the API server's check has passed. In the last one, the API server took about 91 s: it missed its 60 s start period, so its 30 s interval added up to 30 s.
- On 2026-12-04 the scheduler started at 22:09:00, 22 s before the kill. An `up` killed before that point can leave the scheduler not running, and then nothing runs at 18:05. So a limit that is too short costs more than the one false alert ADR-040 expected.
- The build has room. The one build timed after a requirements change, on 2026-12-04, took about 4 minutes (22:00:27 to about 22:04:22).
- The window is fixed. From 17:00, every step at its limit must end before 18:00, ahead of the 18:05 run (ADR-040, decision 1). It must also end inside the unit's `TimeoutStartSec=60min`, or systemd kills the sync before it can alert. At ADR-040's limits, the longest sync takes 59 minutes 10 seconds: five git commands and seven other commands at 2 minutes each (two run checks of three commands, and the image prune), the build, the recreate, and one Slack alert at its 10 s timeout. So a longer recreate needs a shorter build.

**Evening runs that start late (ADR-041).** ADR-041 decision 1 says a VM that is off at 18:05 runs no evening run that day, since `run_immediately` is off. That is not what Airflow 3.3.2 does. `run_immediately` has no effect on a DAG with a `start_date`, and with catchup off the scheduler still starts the newest tick a DAG missed (`airflow/timetables/trigger.py`, lines 97 to 106). So:
- a VM started after a missed 18:05 starts that evening's run as soon as its scheduler is up, which can be the next morning;
- a DAG unpaused before 18:05 starts the previous evening's run;
- a run that had ended starts again when a task of it is cleared, on whatever day that is. Airflow 3.3.2 then resets the run's `start_date` (`clear_task_instances` in `models/taskinstance.py`).

Each of these keeps its `run_after`, so #160's as-of date makes it that evening's run, and it would publish that evening's forecast from downloads made later. ADR-041 kept a manual trigger after midnight from publishing, since such a trigger is back-dated. None of these three runs is back-dated.

**The memory low (ADR-031, ADR-041).** ADR-041 left one question to the first live evening: whether `validate_processed` joins `heavy_memory`. ADR-031's line decides it: a host low under 450 MiB available, confirmed by one re-run. The runbook's sampler ("Memory budget on airflow-vm") measured both evenings:

| Run | Host low (MiB available) | Task processes at the low (RSS) | Scheduler anonymous peak | Stalled for memory |
|---|---|---|---|---|
| `scheduled__2026-12-04T23:05:00+00:00` | 340 at 23:44:40 UTC | `validate_processed` 1790 MiB, `forecast_rows` 464 | 2391 MiB | 5.5 s |
| `scheduled__2026-12-05T23:05:00+00:00`, the re-run | 319 at 23:24:21 UTC | `validate_processed` 1810 MiB, `forecast_rows` 481 | 2370 MiB | 4.7 s |

- Both lows came while `validate_processed` and `forecast_rows` ran side by side. Both wait for `feature_table`, and on both evenings they started together once it ended (23:23:08 UTC on 2026-12-05).
- Alone, `validate_processed` had a low of 723 MiB in ADR-031's baseline.
- The other checks passed on both evenings: `oom_kill` 0 in every container, under 10 s stalled, and the scheduler's anonymous peak under its 2560 MiB limit, though within 250 MiB of it, so flagged.

## Decision

1. **The code sync's limits** (amends ADR-040, decision 3, step 5):
   - `docker compose build`: up to **25 minutes**, down from 30;
   - `docker compose up -d --wait`: up to **10 minutes**, up from 5.

   The rest of ADR-040 stands. From 17:00 the longest sync still takes 59 minutes 10 seconds, so it ends before 18:00 and inside `TimeoutStartSec=60min`. `test_code_sync.py` checks this: it adds the limit of every command in a full rebuild and the alert's timeout, and fails if the sum reaches 60 minutes or the unit's `TimeoutStartSec`. A recreate that runs out of time still alerts and keeps the record, so the next 17:00 plans the same rebuild, from the cached image.

2. **An evening run that starts at or after 00:00 Boston on the forecast day publishes nothing** (amends ADR-041, decision 1 and the "Manual triggers and reruns" consequence):
   - `live_evening()` in `daily_pipeline.py` makes `write_manifest`, `score_forecast` and `evening_summary` skip in a run whose `start_date` is at or after the midnight that ends its as-of date. The log line names the run's due time, its start and that midnight. The full build still runs, and `push_data` still pushes.
   - That covers the scheduler's catch-up after a VM start or an unpause, and a rerun started by clearing a task of a run that had ended. Clearing a task while the run is still going keeps the run's `start_date`, so the rule holds for when the run started.
   - On the VM, the runbook unpauses `daily_pipeline` only from 18:05 to midnight Boston, and `forecast_check` only after 20:00. Each unpause comes after `airflow dags next-execution <dag> --field run_after` shows that evening's tick. The runbook also pauses `daily_pipeline` before the 17:00 sync that first gives it the 18:05 schedule (runbook, "The evening run", "Turning it on").

3. **`validate_processed` joins the `heavy_memory` pool** (amends ADR-031, decision 1, and settles the open item in ADR-041's "Timing" consequence):
   - `HEAVY_MEMORY_TASKS` in `daily_pipeline.py` adds `validate_processed`, so six tasks share the one slot: `ingest_alert_history`, `ingest_static_layers`, `validate_processed`, `schema_and_statistics`, `bias_slicing` and `forecast_rows`.
   - `validate_processed` and `forecast_rows` then run one after the other. When both are ready, Airflow runs the one with the higher priority weight, by default one plus the number of tasks downstream: `validate_processed` (7) before `forecast_rows` (4). The two reports, `schema_and_statistics` and `bias_slicing` (2 each), come after `forecast_rows`, so the forecast never waits for them. A test checks that order.

## Alternatives considered

**The limits:**

| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| **Build 25 minutes, recreate 10 (chosen)** | $0 | Two constants, and a test that adds the limits | A build past 25 minutes alerts, and the stack keeps the old image until a later 17:00 |
| Keep 30 and 5 | $0 | None | The recreate after a build is killed on most evenings that bring one, and a kill before the scheduler starts leaves no 18:05 run |
| Recreate 10 and build 30, with the timer at 16:55 | $0 | A `startup.sh` change and a project 1 apply | As the chosen option, with 5 more minutes of build that no timed build needed |
| Shorten the waits: a longer `start_period` for the API server | $0 | A compose change, so a rebuild and a recreate | Saves up to 30 s of the API server's wait, but the recreate right after a build still passed 5 minutes |
| `up -d` without `--wait` | $0 | One flag | The sync no longer sees a stack that does not come up healthy, and it moves the record anyway |

**Evening runs that start late:**

| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| **Skip the evening tasks of a run that started at or after midnight (chosen)** | $0 | A check in `live_evening()` and a test | A late evening publishes nothing: the next day has no forecast, and `forecast_check` alerts |
| Rely on the runbook's unpause times only | $0 | None | A VM started after midnight, or a task cleared the next day, still publishes a forecast built from later downloads |
| Publish a late run's forecast, marked late | $0 | A contract change (#159) and a change in every reader | The forecast file has no field for it, and a forecast issued on the day it covers is not the evening forecast the project grades |
| Check `run_after` instead of `start_date` | $0 | Low | Catches nothing: a late run keeps its 18:05 `run_after` |

**The memory low:**

| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| **`validate_processed` joins the pool (chosen)** | $0. The two run one after the other instead of side by side, so the forecast lands later by the shorter one's run time: `validate_processed`'s 3 min 54 s on 2026-12-05 (`forecast_rows` took 5 min 07 s) | One name in the constant; two tests | A task that passes the scheduler's 2560 MiB limit is still killed alone (`oom_kill`), and the DAG's alert fires |
| Keep the pool as it is | $0 | None | Both lows stay under ADR-031's line, with the scheduler's anonymous peak within 250 MiB of its limit. A heavier evening could pass the limit, and the kill would stop that evening's forecast |
| An edge from `validate_processed` to `forecast_rows` | $0 | One edge | The same order for these two, but `forecast_rows` would depend on a check whose output it does not read, and ADR-031's rule that a heavy task joins the pool would get an exception |
| Trim `validate_processed`'s memory | $0 | Medium: a change to the validation step in the week of the live run | Only a code change lowers a single task's peak, but it risks the check itself. ADR-031 left trimming to its Later list for the same reason |
| e2-standard-2 (8 GB) | About $56 a month, against about $31 for e2-medium (ADR-031) | A resize in Terraform and an apply | More room, but past the $50 per-member budget |

## Consequences

- **The build** has 25 minutes, about six times the one timed after a requirements change. A build that takes longer alerts, the stack keeps running the old image, and the next 17:00 builds again.
- **The recreate** has 10 minutes: about 2.6 to 3 times the recreates that finished (about 195 to 226 s), and twice the old limit, which recreates ran past on 2026-12-01 and 2026-12-04.
- **The window does not move.** The sync starts at 17:00 and, with every step at its limit, ends by 17:59:10. A later change to a limit has to keep the sum under 60 minutes, and the test fails otherwise.
- **`startup.sh`.** The unit's comment no longer names the limits. That comment is the only change to `startup.sh`, so the project 1 plan shows airflow-vm's `startup-script` metadata changing in place. The VM writes the new unit text at its next boot, and nothing else changes.
- **A late evening publishes nothing.** This applies to a VM started after midnight Boston, and to an evening that failed and was not rerun before midnight. The next day then has no forecast, and `forecast_check` alerts. The late run's full build still updates the data, so the next evening's run starts from current data and publishes as usual.
- **The pool** has six tasks. `write_manifest` waits for both `validate_processed` and `forecast_rows` (`[validated, rows] >> manifest` in `daily_pipeline.py`), as it did before. Side by side, it started when the longer of the two ended; one after the other, it starts only after both, so the forecast lands later by the shorter one's run time. On both evenings that was `validate_processed`: 5 min 42 s on 2026-12-04 and 3 min 54 s on 2026-12-05, against 8 min 17 s and 5 min 07 s for `forecast_rows`. The 2026-12-05 forecast landed at 18:28 Boston; with the pool it would have landed about 4 minutes later, long before the 20:00 check.
- **The expected low** is `validate_processed` alone: 723 MiB in ADR-031's baseline. It reached 1810 MiB RSS on 2026-12-05, near ADR-031's line for a single task, about 1.9 GiB.
- **Tests.** `test_every_step_at_its_limit_ends_before_18_00` and `test_a_hung_recreate_is_an_alert_and_is_planned_again` in `test_code_sync.py`. `test_an_evening_run_that_starts_after_midnight_publishes_nothing`, `test_exactly_the_six_heavy_tasks_use_the_heavy_memory_pool` and `test_in_the_pool_the_forecast_rows_go_before_the_two_reports` in `test_daily_pipeline.py`.

## Revisit when

- A build or a recreate on the VM comes within a few minutes of its limit, or is killed at it.
- The evening run moves from 18:05, or the sync from 17:00.
- Airflow moves past 3.3.2. The guard relies on two behaviors of 3.3.2: the catch-up after a missed tick, and what clearing a task does to `start_date`.
- The forecast contract gains a way to mark a late forecast.
- With the six-task pool, an evening's low is under 450 MiB, confirmed by one re-run, or `validate_processed` alone needs more than about 1.9 GiB (ADR-031's lines).
