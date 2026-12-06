# Agents

The agent service of Boston Resilience Twin: each evening's brief for the person who reviews the forecast. It says which neighborhoods are flagged for tomorrow, which inputs go with each flag (associations, never causes) and how the model is doing, and every number in it cites the file it came from. Gemini on Vertex AI writes the sentences. The code builds every number, every source and every other field, and a deterministic critic must pass the brief before it is stored. Advisory only: a person reviews every brief.

This page is for a teammate or grader who has the repository and may have no access to our Google Cloud projects. Every command below runs without them. The design and its reasons are in [ADR-044](../docs/decisions/ADR-044-response-agent-brief.md); the brief's format is the [agent brief contract](../docs/contracts/agent-brief.md).

The service is built in three parts of #173: this component (the code, its tests and its CI job), then its Cloud Run service, account and deploy script in project 2, then the evening run's call to it. The critic is D20 (#174), in this component: see [The critic](#the-critic).

- [What it does](#what-it-does)
- [Endpoints](#endpoints)
- [How a brief is made](#how-a-brief-is-made)
- [The critic](#the-critic)
- [Settings](#settings)
- [Run it locally without our cloud](#run-it-locally-without-our-cloud)
- [Tests](#tests)
- [Deploy](#deploy)
- [What it produces and where results live](#what-it-produces-and-where-results-live)

## What it does

- **It reads** the evening's forecast file `forecasts/<date>.parquet`, the data manifest of the day before (`manifests/<date - 1>.json`, whose sha256 must be the forecast's `data_version`), the forecast rows file that manifest points to, and the newest monitoring file `monitoring/<date>.json` dated on or before the forecast date. All of them are in the data bucket `boston-resilience-twin-data` (project 1).
- **It builds** the brief's fields in code: the flagged neighborhoods with their probabilities, the inputs associated with each flag, the model's health (F-score, recall and fairness gap) and one claim, with its source, per number.
- **Gemini writes the text** from a list of facts, each with a key such as `{f1}` and a label in words. It never sees or writes a number: the code puts each fact's number in place of its key and rejects a text with any other digit.
- **It checks the text** (the agent's own checks, then the contract schema, then the critic), sends what failed back to Gemini, and tries again within the request's call budget.
- **It stores** a brief that passes as `forecasts/<date>.brief.json`, beside the forecast, with the critic's result in the object's metadata. A brief that does not pass is never stored.

Without the critic (`src/agents/critic.py`, D20) the service answers `no_critic`, calls Gemini zero times and stores nothing: no brief is published unchecked.

## Endpoints

| Route | Who may call it | Status codes |
|---|---|---|
| `GET /health` | On Cloud Run, a caller with `roles/run.invoker` on the service (part 2 grants it to `airflow-vm-sa` only), `roles/run.developer` (`ci-writer`, for the deploy's smoke test) or `roles/run.admin`, with its identity token | 200 `{"status":"ok","gemini_model":"<id>","critic":true\|false}` |
| `POST /brief` | The same | 200 for every outcome, with the status in the body (below); 422 for a body that is not a request; 502 when the service has no Google credentials or the bucket cannot be read or written |

`POST /brief` takes:

```json
{"forecast_date": "2026-11-26", "data_version": "sha256:<64 hex>", "model_version": "1", "max_model_calls": 3, "dry_run": false}
```

`data_version` and `model_version` are the forecast file's own, as the evening run wrote them. A forecast file whose values differ (a rerun replaced it in between) answers `stale`, and nothing is written. `max_model_calls` is what the caller allows of its daily cap; the service never makes more than `max_calls_per_request` (below). `dry_run` is optional: Gemini is called and its text checked, but the critic is skipped and nothing is written, which makes it the smoke test of a deploy.

The 200 body is `{"status", "forecast_date", "brief_uri", "text", "failures", "model_calls"}`. The status is one of:

| Status | Meaning | Written |
|---|---|---|
| `published` | A text passed every check and the critic | `forecasts/<date>.brief.json` |
| `rejected` | No text passed within the calls allowed, or the loop stopped early: a Gemini error that a retry cannot fix, or a critic that crashed. `failures` holds the last reasons | nothing |
| `stale` | The forecast file's `data_version` or `model_version` is not the request's, or the manifest's sha256 is not the forecast's `data_version` | nothing |
| `missing_input` | The forecast file, the manifest or the forecast rows file is not in the bucket | nothing |
| `bad_input` | An input breaks its contract (for example a flagged neighborhood with no row in the forecast rows file, or a forecast rows file whose path, md5 or size is not what the manifest gives), or the fields built from the inputs break the brief's schema; Gemini is not called | nothing |
| `no_critic` | The critic is not installed; Gemini is not called | nothing |
| `dry_run` | A dry run's text passed the agent's checks and the schema | nothing |

`model_calls` is the number of Gemini calls made, so the caller can count them against its daily cap. A call that failed still counts.

## How a brief is made

1. **Read the inputs** (`src/agents/inputs.py`). The forecast file must be a `forecast/v1` file for the requested date. Its flagged neighborhoods are the rows with `prediction` 1, most probable first. The forecast rows file is found through the manifest whose bytes hash to the forecast's `data_version`. Its `content_path` must be the object of the manifest's own `md5` in the DVC remote, and its bytes must have that `md5` and `size_bytes` before they are parsed, so the associations quote the file the manifest describes. With no monitoring file yet, the three health metrics are `{"value": null, "reason": "no data"}`, as the contract says.
2. **Build the fields** (`src/agents/brief.py`). For each flagged neighborhood the associations are, from its row of the forecast rows file:
   - its highest 311 request ratio to its own usual level, when it shows above 1.0;
   - every National Weather Service alert count of 1 or more;
   - forecast precipitation and snowfall that show above 0.0;
   - the forecast strongest gust, when it reaches the National Weather Service Boston office's Wind Advisory gust criterion (46 mph, 20.6 m/s).

   An input with no value is never named. The claims cite the threshold, each flagged probability, each association and each health metric that has a value. A value that several neighborhoods share (weather and alerts are city-wide) is one fact for Gemini and one claim per neighborhood.

   Before any Gemini call, these fields are validated against the [schema](../docs/contracts/schemas/agent-brief.schema.json) with a stand-in text. Fields that break it are `bad_input`: no text could fix them, so no call is spent.
3. **Ask Gemini** (`src/agents/prompt.py`, `src/agents/gemini.py`): one `generateContent` call over the Vertex AI REST API with the service's own credentials, no client library. The prompt follows Google's guidance for Gemini 3:
   - The system instruction has the role, the constraints and the output format in tagged sections, plus one worked example in the same format as a real evening. The example uses East Boston and Hyde Park with facts of its own.
   - The evening's `<context>` follows: the flagged neighborhoods, the facts by key and the health measures without a value.
   - The `<task>` comes last and restates the evening's hard rules.
4. **Check the text** (`src/agents/checks.py`):
   - every key used, no unknown key and no stray brace;
   - no digit outside a key;
   - it begins with "Advisory forecast for tomorrow, for human review.", so a preamble or a title fails;
   - plain text: no `<`, `>`, `*`, `_`, `~`, backtick, `#` or `|`, and no list lines, so Slack and the map can show it as it is;
   - "not causes" when an input is named, and none of the cause words in `config/brief.csv`;
   - every flagged neighborhood named, and no other. Names are read longest first, in any case and with any white space between their words, so "West Roxbury" does not count as naming Roxbury, nor "South Boston Waterfront" as South Boston;
   - the length limit;
   - the contract's rule that each number appears whole in the text.

   Then the schema, then the critic.
5. **Store or retry** (`src/agents/publish.py`).
   - **A rejected text goes back to Gemini** with the next call: its own text, as it wrote it, and the reasons, with a request to revise it. A critic failure that names a claim id, such as `c8`, reaches Gemini as that claim's key, such as `{f4}`: Gemini never sees claim ids, and claims that share a value share a key.
   - **A Gemini error that a retry can fix** waits before the next call: a 408, 429, 500, 502, 503 or 504 from Vertex AI, a lost connection, or a reply cut off at the output limit or with no text. The first wait is `gemini_retry_wait_seconds` (5 s) and each next wait doubles, as Vertex AI's retry strategy page advises.
   - **The worst case** is three calls of up to 60 s plus 15 s of waits, about 3 minutes 15 seconds. That is inside part 2's 300-second request timeout.
   - **Some failures stop at once:** any other Gemini error, or a critic that crashes, since no other text can fix them.

The critic is found at startup as `agents.critic` with a function `check(brief, read)`, where `read(uri)` returns a source file's bytes, and it returns a list of failures (empty means pass). [The critic](#the-critic) says what it checks.

## The critic

`src/agents/critic.py` (D20, #174) is the last check before a brief is stored, and a deterministic one: no model is involved, so the same brief and files always get the same answer. The service runs it after the agent's own checks and the schema, and `/health` shows `"critic":true` when it is installed. It reads every allowed file a claim cites, and the manifest that names the forecast rows file, through `read`. It shares no code with `inputs.py`, `brief.py` or `checks.py`, so a mistake in making a brief is not repeated in checking it. It checks the brief against the [agent brief contract](../docs/contracts/agent-brief.md):

- **Every number matches its cited source exactly.**
  - Each claim cites one of the contract's three files: the forecast file of the brief's date; a monitoring file dated on or before it; or the forecast rows file named by the manifest of the day before, whose sha256 must be the forecast's `data_version`. A claim on the forecast file or the forecast rows file names its row (the unit and the forecast date); a claim on a monitoring file names none. A file outside these is never read.
  - The contract's rule for every claim: `value` is the source's value exactly; `display` is that value at the display's decimals (0.1873 shows as 0.19); and `display` stands in the text as a whole number (0.1 does not match inside 0.14). Claim ids are unique.
  - Every number in the text is a claim's `display`, which the contract's v1 leaves to #174. A minus sign written as U+2212 belongs to its number, and a numeral such as ½ or ² counts as a number too. Every association has a claim on the forecast rows file with its unit, input and value. Every `model_health` value has a claim on that metric's field of a monitoring file, and one monitoring file gives all of them, with f1 and recall from one window, as the contract copies `model_health` from one monitoring output.
- **The flagged neighborhoods match the forecast file.** `flagged` is the forecast's rows with `prediction` 1, most probable first and then by unit, with their probabilities. `data_version` and `model_version` are the forecast's. The text names every flagged neighborhood and no other, with names read longest first, in any case and with any white space between their words ("ALLSTON" names Allston).
- **No input is described as a cause.** Apart from the phrase "not causes", the text may use no cause word, except in a sentence about model health: one that names model health, or has the number of a claim on a monitoring file, and names no input (its column, or the number of a claim on the forecast rows file) and no neighborhood, as in the contract's example: "Model health is not measured yet because no forecast has been graded." So "Strong gust forecasts caused these flags." fails, though it names no column or number. A sentence ends at ".", "!" or "?" before white space and a capital letter, not after "e.g." or "i.e." and not at a line break alone, so a cause word stays in one sentence with the neighborhood it is about. The cause words are `config/brief.csv`'s, so the agent's own checks refuse them first; the critic keeps its own copy, and a test fails when the two differ. A brief with associations must also say they are associations, "not causes".

It returns the failures as a list; an empty list is a pass. A failure about a claim begins with the claim's id, such as `c3`, which the service turns into the key Gemini wrote (`{f3}`) when it asks for a revision. A cited file that does not exist is a failure, and without a forecast file that is `forecast/v1` (its `contract` key-value metadata, which the agent also requires) the critic checks nothing else. A number too large for a float, or JSON nested too deeply to read, is a failure, not a crash. Any other storage error passes up, and the service answers 502.

What it does not catch:

- **A changed forecast rows file.** The critic does not hash it: the agent checks its md5 and size against the manifest when it builds the brief, and the DVC remote names each object by its md5.
- **A null health metric, or an older monitoring file.** A null metric has no claim, so it is not compared with any monitoring file, even one another claim cites, and a brief whose three metrics are null cites none. One file must give all of `model_health`, but the critic cannot tell that it is the newest one dated on or before the forecast: it is given a reader, not a listing of the monitoring files.
- **Numbers in the wrong place.** A claim holds no position in the text, so two numbers swapped, such as Roxbury's probability written where Dorchester's belongs, pass while each stands somewhere in the text.
- **A cause in plain words in a sentence about model health,** such as "Model health aside, strong gusts caused these flags.": it names model health and no neighborhood, column or input number, so its cause word passes, as the contract's example needs. The agent's own checks refuse each of these cause words anywhere, since `config/brief.csv` lists the same words (a test keeps the two lists equal), so such a text does not reach the critic from this service.

## Settings

Two files in `config/`, each validated at startup (the service refuses to start on a bad one):

- `brief.csv`: the bucket, the Gemini model, location, thinking level, output cap and timeouts, the calls per request, the monitoring window, the decimals each kind of number is shown with, the association rule's limits and the cause words. Each row's `note` says why it has its value.
- `feature_labels.csv`: the inputs the brief may name, their kind, and the words Gemini is given for each. A label has no digits.

The environment says where the service runs:

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_PROJECT` | none, required | The project 2 id, where Vertex AI is called |
| `AGENT_CONFIG_DIR` | `/app/config` | The folder with the two files above |
| `SCHEMAS_DIR` | `/app/contracts/schemas` | The contract schemas, copied into the image from `docs/contracts/schemas` |
| `PORT` | `8080` | The port uvicorn listens on (Cloud Run sets it) |

## Run it locally without our cloud

This needs Docker only. A brief needs the data bucket and Vertex AI, so a local run shows the service starting, its health and its refusals. The tests below build real briefs from the contract fixtures. From the repo root:

```bash
docker build --target runtime -f Agents/Dockerfile -t agents .
docker run --rm agents
docker run -d --rm --name agents -e GEMINI_PROJECT=example-project -p 8082:8080 agents
curl -s http://127.0.0.1:8082/health
curl -s -w ' %{http_code}\n' -X POST -H 'Content-Type: application/json' -d '{"forecast_date":"2026-11-26","data_version":"sha256:7ea796239d5557bf9a541595d7950b1e8d5bd5d1ae2b1cd07c2ed3e8c5a1faa4","model_version":"1","max_model_calls":1,"dry_run":true}' http://127.0.0.1:8082/brief
docker stop agents
```

Expected:

- The first `docker run` prints `agents: GEMINI_PROJECT is ''; set it to the project 2 id` and exits 2.
- `/health` prints `{"status":"ok","gemini_model":"gemini-3.8-flash","critic":true}`.
- The `POST` prints `{"detail":"no credentials: DefaultCredentialsError"} 502` after a few seconds, while Google's auth library looks for credentials the container does not have.
- `docker logs agents` (before the stop) holds one JSON line per request after uvicorn's startup lines, here `{"severity": "ERROR", "message": "brief 2026-11-26 failed: no credentials: DefaultCredentialsError", "event": "brief_error", "forecast_date": "2026-11-26", "service_revision": "local", "error": "no credentials: DefaultCredentialsError"}`.

Run on 2026-12-06 on main at `aaf4883`, each command printed what is listed above.

## Tests

The tests run in the `test` stage of the image, on the packages that ship, with no network, exactly as the Agents job of [`component-ci.yml`](../.github/workflows/component-ci.yml) runs them (the job is `agents` in [`ci.yml`](../.github/workflows/ci.yml)). They use the contract's fixtures, a fake bucket, a fake Gemini, and a stand-in critic or the real one, and check each brief they publish against the schema and the contract's critic rules. The fake bucket holds the fixtures as one consistent evening: the fixture manifest gives the forecast rows file an md5 and a size its bytes do not have, so the tests store that file under its own md5 and rewrite the manifest's entry and the forecast's `data_version` to match.

The offline eval set (`tests/scenarios.py`, run by `tests/test_scenarios.py`) builds five evenings in memory from the fixtures, by rewriting the forecast's threshold and picking a monitoring file:

- three flags, health not measured;
- three flags, too few graded surges;
- three flags, health measured;
- a quiet evening with nothing flagged;
- nine flags with health measured, the longest brief. Roxbury and South Boston Waterfront are flagged there, but West Roxbury and South Boston are not.

For each evening, the tests check three things:

- the prompt holds no digit outside a key;
- a text that follows every rule is published and keeps the schema and the contract's rules;
- each typical model mistake is caught by its own check and no other. The mistakes are a preamble, a title, markdown, a list, a date, a cause word, a neighborhood that is not flagged (the example's East Boston included), a near-miss name (West Roxbury for Roxbury, South Boston for South Boston Waterfront) and a key left out.

The critic's tests (`tests/test_critic.py`) check it on its own and inside the service:

- the contract's example brief passes against the D5 files as they are, and so does a copy of it with model health measured;
- one broken copy per failure kind fails with that failure and no other: each check in [The critic](#the-critic), a missing or unreadable file, and a brief out of shape;
- the service finds this critic at startup and publishes through it, every evening of the eval set included, and a forecast replaced while Gemini writes is caught, so nothing is stored.

From the repo root:

```bash
docker build --target test -f Agents/Dockerfile -t agents:test .
docker run --rm --network none agents:test python -m pytest tests --cov=agents --cov-fail-under=70 --cov-report=term-missing
```

The second command exits non-zero below 70 percent line coverage. Run on 2026-12-06 on main at `aaf4883`, every test passed and the run ended with `Required test coverage of 70% reached`. The package-version tests in `tests/test_lock.py` check the image's installed packages, so they pass only in the image, as Serving's do.

## Deploy

This needs our cloud. The workflow [`agent-deploy.yml`](../.github/workflows/agent-deploy.yml) runs [`scripts/deploy.py`](scripts/deploy.py) as `ci-writer`, which only `main` can use (ADR-030), so it cannot run on a pull request. It runs after each merge to `main` that changes what the image is built from (`Agents/` apart from this README and the tests, `docs/contracts/schemas`, `Model-Development/requirements.lock`) or the workflow itself, and from the Actions tab. The script:

1. refuses uncommitted changes under `Agents`, `docs/contracts/schemas` and `Model-Development/requirements.lock`, and a `HEAD` that is not the tip of `origin/main`;
2. builds the `runtime` stage, tagged `brt-agent:<the commit's first 12 characters>` in the `brt-images` repository of project 2 ([`deploy.csv`](deploy.csv));
3. pushes it and reads its digest;
4. points `brt-agent` at the image by digest with one Cloud Run Admin API PATCH of the container and the template labels (`git-commit`), the fields `agent.tf`'s `ignore_changes` lists, and waits until the new revision is ready;
5. smoke-tests it: `GET /health` must answer `"status":"ok"` and `"critic":true`, then a dry run of `POST /brief` for the newest `forecasts/<date>.parquet` in the data bucket, with that forecast's own `data_version` and `model_version`. Gemini writes a text and the agent checks it, but no critic runs and nothing is written (ADR-044 decision 11), so `/health` is where the smoke test sees the critic: a revision without it would end every brief `no_critic`. The dry run passes only on the status `dry_run`.

A run that passes ends with two lines like these (the tests' values):

```text
brt-agent: revision brt-agent-00002-xyz serves us-east1-docker.pkg.dev/boston-resilience-twin-p2/brt-images/brt-agent@sha256:<64 hex> (commit 0123456789ab), in place of <the image it replaced>
smoke test: /health {"status": "ok", "gemini_model": "gemini-3.8-flash", "critic": true}; the dry run for 2026-11-26 passed after 1 Gemini call(s)
```

The first run, [47692920582](https://github.com/PritKalariya/boston-resilience-twin/actions/runs/47692920582), deployed main at `767da4d` (#226) on 2026-12-06 and passed every step, the smoke test included.

A run that fails exits 2 with one line naming the step, such as `deploy failed at step smoke: ...`. The new revision serves as soon as it is ready, because the service sends all its traffic to the latest revision (Terraform's setting), so a failed smoke test leaves the new revision serving. The failure's last line then names the digest of the image it replaced. **To put that image back**, run "Agent deploy" from the Actions tab on `main` with the digest as `image_digest`. The script deploys a digest only if an earlier revision of `brt-agent` ran it, and reuses that revision's `git-commit` label.

A dry run costs about 1.3 cents of Gemini, and at most about 10 cents if it takes all three calls (ADR-044, "Consequences"). The images and their cost are in the runbook's [The agent service (#173)](../docs/runbook/project-2-terraform.md#the-agent-service-173).

## What it produces and where results live

- **Briefs** at `gs://boston-resilience-twin-data/forecasts/<date>.brief.json`, beside the forecast they describe, in the [agent brief contract](../docs/contracts/agent-brief.md)'s format. The object's custom metadata holds `critic` (`pass`), `critic_checked_at_utc`, `gemini_model`, `model_calls` and `service_revision` (the Cloud Run revision, which names the image and so the code, prompt and settings that wrote it). A rerun of the same date overwrites it.
- **Logs** are JSON lines on stdout, which Cloud Run sends to Cloud Logging in project 2.
  - Each line's `severity` becomes the entry's severity: `INFO` for `published` and `dry_run`, `WARNING` for every other status, `ERROR` for `brief_error`. Its `message` is the line Logs Explorer shows, for example `brief 2026-11-26: published after 1 Gemini call`.
  - A `brief` line holds the status, the date, `dry_run`, the calls, the model, `service_revision` (`K_REVISION` on Cloud Run, `local` elsewhere), the token counts, the failures, the brief's URI and the latency.
  - It also holds `attempts`, one record per Gemini call: its number, its result (`passed`, `gemini_error`, `checks_failed`, `schema_failed`, `critic_failed` or `critic_crashed`), the failures, the tokens, the call's time and, when rejected, Gemini's text. So the first-call pass rate and the failures per check come straight from the logs.
  - A `brief_error` line means the service had no Google credentials or the bucket failed.
  - No log line holds a credential or the prompt.
- **It writes nothing else.** It posts nothing to Slack: the evening run's `evening_brief` task does that from the service's answer, and keeps the evening's count of Gemini calls (`Data-Pipeline/scripts/agent_brief.py`, part 3).
