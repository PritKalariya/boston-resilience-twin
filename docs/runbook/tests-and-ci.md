# Runbook: Tests and CI

## Tests

One command runs the full suite (#38). It needs Docker only:

```bash
docker compose run --rm --build test
```

It builds `brt-airflow:local` from `airflow.Dockerfile` (cached after the first
build, so `--build` costs seconds unless `Data-Pipeline/requirements.txt`
changed), then runs `Data-Pipeline/tests/run_tests.sh` in it:

1. prints the Python and Airflow versions and stops unless Python is 3.12 (ADR-013);
2. runs every test in `Data-Pipeline/tests` and `Model-Development/tests`, the DAG
   tests included (`test_daily_pipeline.py` parses `Data-Pipeline/dags` with Airflow's
   DagBag);
3. prints the line coverage of each module in `Data-Pipeline/scripts/` and fails
   below the bar in `.coveragerc` (70 percent).

The `test` service in `docker-compose.yaml` starts nothing else and is not part
of `docker compose up`. It gets no `.env`, no keys, no database and no network,
mounts only what the tests read (read-only), and hides `Data-Pipeline/data`
behind an empty folder, so a run on a laptop sees what CI sees. It sets
`BRT_TEST_SERVICE=1`: there a DAG test fails instead of skipping when Airflow is
missing, and `test_test_service.py` checks that no key, `.env` or network
reached the container.

Arguments replace the full suite and go to pytest. `--no-cov` drops the coverage
report and bar, which a partial run would miss:

```bash
docker compose run --rm test Data-Pipeline/tests/test_dvc_push.py --no-cov   # one file
docker compose run --rm test -x -k dvc --no-cov                               # stop at the first failure
```

CI also runs the deployment contract tests (#159) in their own step after the
full suite: `docker compose run --rm test docs/contracts/tests --no-cov`. They check the contract schemas, fixtures and
cross-field rules and that the fixtures are in line with `docs/contracts/tools/build_fixtures.py`
(see [docs/contracts/README.md](../contracts/README.md)).

- **`ADR-013 pins Python 3.12, but this is 3.x`.** The script ran outside the
  image, for example `bash Data-Pipeline/tests/run_tests.sh` on the host. Use
  the compose command.
- **`Required test coverage of 70% not reached`.** New code lacks tests. The
  report lists each module's missing lines; add tests rather than lowering the bar.
- **`Read-only file system`.** A test wrote into the repo; write to pytest's
  `tmp_path` instead.
- **Linux: `Permission denied` on a mounted file.** The container runs as
  `AIRFLOW_UID` (README, Linux setup), which must be able to read the checkout.
- **On the host,** `python -m pytest Data-Pipeline/tests` still runs with
  Python 3.12 (README, "Tests"), but the DAG tests skip there: Airflow comes
  only with the image.

## CI

`.github/workflows/ci.yml` runs on every pull request and every push to
main: check Python is 3.12, `ruff check .` (errors only, rules in
`ruff.toml`), then the test command `docker compose run --rm --build test`
("Tests" above). So CI runs the DAG tests in the Airflow image and fails below
the coverage bar; a second step, `Contract tests (#159)`, runs the contract tests
(see "Tests" above). It uses no secrets, the test container has no network, and
`Data-Pipeline/tests/conftest.py` blocks network access in every test, so a
test that calls a live API or Cloud Storage fails with `NetworkBlocked`.
The job is cancelled after 15 minutes: on a fresh runner the image is built
from scratch, which takes a few minutes before the tests start.

Run the same checks locally before pushing:

```bash
ruff check .
docker compose run --rm --build test
```

**Jobs and the aggregator (ADR-037, #159).** `ci.yml` has these jobs, all started
together:

| Job id | Name | What it runs |
|---|---|---|
| `lint-and-test` | `Lint and test (Python 3.12)` | The steps above (the required check today) |
| `component-template` | `Component template` | `.github/workflows/component-ci.yml` on `.github/component-template`, which proves the component pattern on every pull request |
| `serving` | `Serving` | `.github/workflows/component-ci.yml` on `Serving` (build context: the repository root), with `cov_source: serving /app/scripts` |
| `monitoring` | `Monitoring` | `component-ci.yml` on `Monitoring/` (#163): the monitor workflow's dispatch rule, stubs and Slack message |
| `ci` | `ci` | Always runs, after the others; fails unless every job in its `needs` succeeded |

Each component has its own image (a Dockerfile with a `runtime` and a `test` stage), its
own job and its own coverage bar: `component-ci.yml` builds the component's `test`
target with the component folder as the build context and runs
`python -m pytest tests --cov=<cov_source> --cov-fail-under=70` in it with no
network. The 70 is written in that file and is not an input.

**Add a component.** Copy `.github/component-template` (its README lists what to
rename), then add a caller job to `ci.yml` and the job id to `needs` of `ci`:

```yaml
  serving:
    name: Serving
    uses: ./.github/workflows/component-ci.yml
    with:
      component: Serving
      context: .
      cov_source: serving /app/scripts

  ci:
    needs: [lint-and-test, component-template, serving]
```

`Model-Development/tests/test_ci_workflows.py` fails when a job is missing from
`needs`, a caller omits `component` or `cov_source`, or `component-ci.yml` loses its
bar, `--network none`, or gains a cloud token permission.

**Run a component's tests locally.** The two commands CI runs, from the repo
root (Docker only), shown for the template:

```bash
docker build --target test -f .github/component-template/Dockerfile -t component-template:test .github/component-template
docker run --rm --network none component-template:test python -m pytest tests --cov=component_template --cov-fail-under=70 --cov-report=term-missing
```

For another component, replace the folder, the tag and the `--cov` package. The second
command exits non-zero below 70 percent.

**Making the check required (repo admin, once).** After the workflow has run
once on a pull request, open Settings, Branches, the rule for `main`, tick
"Require status checks to pass before merging", search for
`Lint and test (Python 3.12)`, add it, and save. Once the `ci` aggregator is on
`main`, require `ci` instead and remove `Lint and test (Python 3.12)`, so a new
component's job is covered without another settings change. If the job name in
`ci.yml` ever changes, update the required check too, or every pull request
waits for a check that never reports.

- **`NetworkBlocked: test tried to look up ...` or `... tried to connect to ...`.**
  The test reaches the internet; a request by host name usually fails at the
  lookup. Connections to `127.0.0.1` and `::1` are allowed. Save a small
  response under the test's fixtures, or patch in a
  fake (see `test_pipeline_steps.py`, which replaces `static_layers.download`),
  instead of calling the API.
- **Lint fails with `F401` (unused import) or `F841` (unused variable).**
  Remove it, or run `ruff check --fix .`.
- **`Check Python is 3.12` fails.** `.python-version` changed; ADR-013 pins 3.12.
