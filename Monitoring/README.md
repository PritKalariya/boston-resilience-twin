# Monitoring (#163, ADR-037)

The code of the monitor workflow, `.github/workflows/monitor.yml`. Each evening at 20:30 Boston (01:30 UTC) the workflow grades the forecasts, checks drift, decides whether to retrain and, when the decision says so, dispatches a retrain of `model.yml`. This component holds the part that makes the call; the workflow does the downloads, the GitHub calls and the Slack post around it. The operating steps are in [docs/runbook/monitoring.md](../docs/runbook/monitoring.md#monitor-workflow-163).

## What it does today

| Step | Module | Now | Replaced by |
|---|---|---|---|
| Grade | `monitoring.stubs grade` | reads `manifests/latest.json`, says what it will grade, writes nothing | #169: graded rows and `monitoring/<date>.json` |
| Drift | `monitoring.stubs drift` | reads `manifests/latest.json`, says which forecast rows it will compare, writes nothing | #169: Evidently drift in `monitoring/<date>.json` |
| Decide | `monitoring.stubs decide` | reads today's `monitoring/<date>.json` and `monitoring/decisions/latest.json`, writes nothing | #170: `monitoring/decisions/<date>.json` and `latest.json` |
| Plan the dispatch | `monitoring.dispatch` | dispatch or not, and why (below) | stays |
| Slack | `monitoring.notify` | "Retraining triggered" on a dispatch, nothing on a quiet day, the failed step on a failure | stays |

The plan and the stubs read a local copy of the data bucket's layout (`docs/contracts/README.md`, "Where files live") and check each contract file they read against its JSON Schema in `docs/contracts/schemas/`. They call no service, so the image runs them with no network. The one exception is `monitoring.notify`: it runs on the runner, not in the image, reads only the plan, and posts to Slack. The stubs write nothing, so the workflow never puts a made-up monitoring output or decision in the bucket.

## The dispatch rule

`monitoring.dispatch` reads `monitoring/decisions/latest.json` (retrain-decision/v1), `manifests/latest.json` (manifest/v1) and `model.yml`'s recent runs on main as `gh run list --branch main --json status,conclusion,displayTitle,event,url,createdAt` prints them, and writes a plan:

1. A person's reason forces one retrain, whatever else holds.
2. No decision file, or one dated another day than today (Boston): no dispatch.
3. The decision says no retrain: no dispatch.
4. The decision was already dispatched (a dispatched run is named `Model: retrain, decision <date>: <reasons>`): no dispatch, forced or not. A run that succeeded, failed or has not finished counts; a cancelled one does not, since it never ran. A name whose date does not parse is skipped.
5. Unless the decision is `forced`: a `model.yml` run on main in progress, or the cooldown of the newest earlier dispatched decision running past today: no dispatch.
6. Otherwise one dispatch, with `reason` and `manifest` for `model.yml`.

The plan:

```json
{"dispatch": true, "forced": false, "reason": "decision 2026-12-03: fairness_gap",
 "title": "Model: retrain, decision 2026-12-03: fairness_gap",
 "manifest": "gs://boston-resilience-twin-data/manifests/2026-11-25.json",
 "decision_date": "2026-12-03", "why": "the decision says retrain"}
```

Exit codes: 0 the plan was written, 2 a contract file that does not match its schema, a `replay` decision in the live folder, or a bad argument.

## Layout

```
Dockerfile                runtime stage (ships: packages, schemas, src/) and test stage (adds jq, fixtures, the two workflow files, tests/)
Dockerfile.dockerignore   the build context is the repo root, minus what the Dockerfile does not copy
requirements.txt          jsonschema and what it needs, pinned
requirements-test.txt     pytest, pytest-cov, PyYAML
src/monitoring/           contracts.py, dispatch.py, stubs.py, notify.py
tests/                    the rule, the stubs, the Slack message, checks on monitor.yml and model.yml, and
                          monitor.yml's step scripts run against a fake gcloud and gh (test_workflow_steps.py)
```

`notify.py` imports the standard library only: the workflow runs it on the runner, where the webhook is.

## Run it locally

From the repo root (Docker only), the two commands CI's `monitoring` job runs:

```bash
docker build --target test -f Monitoring/Dockerfile -t brt-monitor:test .
docker run --rm --network none brt-monitor:test python -m pytest tests --cov=monitoring --cov-fail-under=70 --cov-report=term-missing
```

The runbook's [The plan on a laptop](../docs/runbook/monitoring.md#the-plan-on-a-laptop) runs the plan on D5's fixtures.
