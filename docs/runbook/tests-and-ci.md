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
   DagBag), in parallel with pytest-xdist (#165);
3. prints the line coverage of each module in `Data-Pipeline/scripts/` and
   `Model-Development/scripts/` and fails when either folder, on its own, is below the
   bar in `.coveragerc` (70 percent).

Two variables change what the full run does (`run_tests.sh`, #165):

```bash
BRT_TEST_SUITES=Model-Development docker compose run --rm --build test   # one folder's tests and its bar only
BRT_TEST_WORKERS=0 docker compose run --rm --build test                  # one process, to rule out a parallel-only failure
```

`BRT_TEST_SUITES` takes `Data-Pipeline`, `Model-Development` or both (the default); empty
runs no tests. `BRT_TEST_WORKERS` takes a number of pytest workers, `logical` (one per
logical CPU) or `auto` (one per physical core: 2 on CI's 4-vCPU runner). Unset, it is one per
logical CPU, at most 8 (4 on CI): past that a laptop gains little and each worker holds its
own copy of the test data.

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
- **A test fails in the full run but passes alone.** The tests run in parallel, in
  an order that changes between runs, so a test that depends on another test's
  state or on a fixed file name fails only sometimes. Rerun with
  `BRT_TEST_WORKERS=0` to confirm, then give the test its own `tmp_path` or
  fixture instead of shared state.
- **Linux: `Permission denied` on a mounted file.** The container runs as
  `AIRFLOW_UID` (README, Linux setup), which must be able to read the checkout.
- **On the host,** `python -m pytest Data-Pipeline/tests` still runs with
  Python 3.12 (README, "Tests"), but the DAG tests skip there: Airflow comes
  only with the image.

## CI

`.github/workflows/ci.yml` runs on every pull request and every push to
main. The `Lint and test (Python 3.12)` job checks Python is 3.12, runs
`ruff check .` (errors only, rules in `ruff.toml`) and the `dvc.lock` check, then
the test command ("Tests" above) on the Airflow image. So CI runs the DAG tests
in the Airflow image and fails below the coverage bar. A second step,
`Contract tests (#159)`, runs the contract tests (see "Tests" above) on the same
image whenever the image was built. It uses no secrets, the
test container has no network, and `Data-Pipeline/tests/conftest.py` blocks
network access in every test, so a test that calls a live API or Cloud Storage
fails with `NetworkBlocked`. The job is cancelled after 15 minutes.

What keeps it fast (#165):

- **Parallel tests.** `run_tests.sh` runs pytest with one worker per logical CPU, at
  most 8 (`--dist worksteal`, so an idle worker takes tests queued for a busy one), and
  the test service gives each worker one OpenMP and BLAS thread (`OMP_NUM_THREADS=1`
  and the like in `docker-compose.yaml`), so model fits in different workers do not
  fight over the CPUs. LightGBM's scikit-learn API ignores `OMP_NUM_THREADS` when
  `n_jobs` is unset and starts a thread per physical core, so
  `Model-Development/tests/training_helpers.py` makes it follow `OMP_NUM_THREADS` in
  the tests only; training keeps LightGBM's default. Coverage uses Python 3.12's `sys.monitoring`
  (`COVERAGE_CORE=sysmon`), which measures the same lines at less cost.
- **Only the folders a pull request reaches.**
  `.github/scripts/test_scope.py` diffs the pull request against its base and
  sets `BRT_TEST_SUITES`: a change inside `Model-Development/` tests that folder,
  one inside `Data-Pipeline/` tests that one, and each also runs when a file the
  other reads from it changes (`READS_FROM_OTHER` in the script; for example
  `Data-Pipeline/dvc.lock` runs both). A change to a shared file runs every test:
  anything the test service builds from or mounts outside the two folders
  (`.github/`, `docs/data/`, `docker-compose.yaml`, `airflow.Dockerfile`,
  `docs/contracts/`, `.coveragerc` and the rest of `SHARED` in the script), plus
  `Data-Pipeline/requirements.txt` and `run_tests.sh`. A pull request that
  changes nothing the tests can see, such as docs or Terraform only, builds
  nothing and runs no tests, and the check still passes. The exception is
  `Deployment/terraform/startup.sh`: the test service mounts it for
  `test_code_sync.py` (#162), so a change to it runs every test.
  `test_every_test_service_mount_is_in_scope` in `test_ci_scope.py` fails when the
  test service mounts a path that is neither a component folder nor in `SHARED`. Main always runs every
  test with both bars, and so does a pull request whose diff fails.
  `test_ci_scope.py` fails when one folder starts reading a file of the other
  that `READS_FROM_OTHER` does not list: add the path there.

The image is built from scratch on every run (about 50 to 80 s: the base image
pull, apt and pip), in the background from the start of the job while lint and
the `dvc.lock` check run, and the test step waits for it. It is not built from a
layer cache. On PR #194 (run 45070449553) a GitHub
Actions layer cache made the build slower: 173 s with an empty cache and 69 s
with a warm one, because loading the 2 GB image into Docker took 45 s on its
own. Revisit if the image gets much smaller or the pip step much longer.

The `Terraform fmt and validate` jobs, one per root (`Deployment/terraform`,
`Deployment/terraform-project2`), run `terraform fmt -check -diff`, then
`terraform init -backend=false` and `terraform validate` with Terraform 1.16.4.
Without the backend no state is read and no Google credential is needed; init
only downloads the providers. They run beside the lint and test job, so they add
no time to it.

- **`terraform fmt -check` fails.** Run `terraform fmt` in that root and commit
  the result.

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
| `terraform` | `Terraform fmt and validate (<root>)` | `terraform fmt -check` and `validate` for both roots (above) |
| `serving` | `Serving` | `.github/workflows/component-ci.yml` on `Serving` (build context: the repository root), with `cov_source: serving /app/scripts` |
| `agents` | `Agents` | `component-ci.yml` on `Agents/` (#173, build context: the repository root), with `cov_source: agents`: the daily brief with a fake Gemini, and the offline eval set |
| `monitoring` | `Monitoring` | `component-ci.yml` on `Monitoring/` (#163, #169): grading, drift, the dispatch rule and the Slack message |
| `retraining-controller` | `Retraining-Controller` | `component-ci.yml` on `Retraining-Controller/` (#170, build context: the repository root), with `cov_source: retraining`: the rule, the decide step and the replay |
| `frontend` | `Frontend` | Node's built-in test runner on `Frontend/tests` (#172, #239): the page's data loading, the rules of its five tabs and the files it ships, in a pinned Node image (below) |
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

**The map page's tests (#172).** `Frontend/` has no Python, so it is not a
`component-ci.yml` caller. The `frontend` job runs Node's built-in test runner in
`node:26.14.0-slim`, pinned by digest, with the checkout mounted read-only and no
network, and fails below 70 percent line coverage of the page's modules the tests load
(`forecast.mjs`, `insights.mjs` and `labels.mjs`; `map.mjs` and the tabs' modules draw in
the browser, and the local run in
[Frontend/README.md](../../Frontend/README.md#run-it-locally) is their check). The same
command on a laptop, from the repo root:

```bash
docker run --rm --network none -v "$PWD:/repo:ro" -w /repo \
  node:26.14.0-slim@sha256:0266f6c9d930c7e62881a56f737231ea23fc02b0e96703da0784a09032f71389 \
  node --test --experimental-test-coverage --test-coverage-include='Frontend/*.mjs' \
  --test-coverage-lines=70 'Frontend/tests/*.test.mjs'
```

It exits non-zero on a failing test or below 70 percent. To move to a newer Node, change
the tag and the digest in `ci.yml`, here and in `Frontend/README.md` together.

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
