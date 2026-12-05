# ADR-044: The daily brief: Gemini writes the words, code writes the numbers, and nothing is stored unless the critic passes it

- Status: proposed
- Date: 2026-12-04
- Owner: Pu1ni2
- Phase: deploy

## Context

#173 (D19) asks for an agent service on Cloud Run in project 2 that writes each evening's brief from the forecast and monitoring files, every number citing its source in the [agent brief contract](../contracts/agent-brief.md)'s format. Gemini on Vertex AI writes the text, under a daily call cap and with a cost note. The runtime account gets only Vertex AI use, `roles/storage.objectViewer` on the data bucket and `roles/storage.objectUser` conditioned to `forecasts/*.brief.json` (ADR-037 decision 8, lines 83 and 84). The service runs after the evening forecast, stores the brief beside it, and the brief reaches Slack only after the D20 critic (#174) passes it. It is tested offline with a fake model client.

What is already fixed elsewhere: ADR-037 puts the agent service in project 2 and the critic inside it, on its identity (line 86). The contract fixes the brief's fields and the critic's three rules. ADR-036 grants `run.invoker` per service to `airflow-vm-sa` (line 15). ADR-030 rejects `roles/aiplatform.user`, which also deletes models, trains, deploys endpoints and calls Gemini (line 65), and gives each Deployment runtime account its own grants (line 81).

Two facts shape the design. A language model rounds and invents numbers; the contract's first "Where it breaks" is "the model rounds a number", and its v1 critic does not catch a number with no claim (line 70) or causal wording (line 91). And the brief is advisory: one that is late or missing costs nothing, while a wrong number or a causal claim in front of a reviewer costs trust.

#173 is built in three pull requests: the `Agents/` component and its tests (part 1), the Cloud Run service, its account and its deploy script (part 2), and the evening run's call (part 3, in the evening run that #205 added).

## Decision

### 1. The VM asks, the agent writes the brief, the VM posts to Slack

After the evening forecast is scored, `daily_pipeline` calls `POST /brief` on the agent service as `airflow-vm-sa` with an identity token (part 3), with the forecast's date, `data_version` and `model_version`, and the calls it allows. `airflow-vm-sa` is the service's only `run.invoker` (ADR-036). The agent reads the inputs and writes `forecasts/<date>.brief.json` with its own grants (ADR-037). It answers with a status and, when published, the text. The VM posts the text to Slack, or an alert naming the status and the failures.

- Chosen against: the agent posting to Slack, and an event trigger on the forecast object.
- Why: the Slack webhook is a project 1 secret rendered into the VM's `.env` (ADR-034), and #173 gives the agent no secret. A second copy in project 2 would need its own writers and grant. The project has no event DAG (CLAUDE.md), and a call from the run that wrote the forecast needs no trigger to watch.
- Breaks when: the answer is lost after the brief was written. The VM then alerts a failure although the brief is stored; a rerun overwrites it.

### 2. Model health: the newest monitoring file on or before the forecast date, on the 30-day window

`model_health.f1` and `.recall` are copied whole from `windows.30d` (the setting `monitoring_window`), and `fairness_gap` from `fairness.gap`, of the newest `monitoring/<date>.json` dated on or before the forecast date. With no monitoring file yet, each is `{"value": null, "reason": "no data"}` (the contract, line 68). A metric whose value is null gets no claim, and the text says in words that it is not measured yet.

- Why 30 days: the contract's own example field is `windows.30d.f1.value` (line 49), and the fairness gap is computed over 30 days (`monitoring-output.md`, line 55), so the three numbers share one window. The contract does not name the window; its owner is asked to confirm.
- Why "on or before": a rerun of an old date does not quote a later file.
- Breaks when: the monitoring contract moves a field. The critic reads the field at the claim's path, so a moved path fails the brief rather than misquoting it.

### 3. Associations: a fixed rule at natural boundaries, never tuned

For each flagged neighborhood, from its row of the forecast rows file, the brief names:

- its highest 311 request ratio to its own usual level (`snow_ice_rel_*`, `tree_rel_*`, where 1.0 is usual), when it shows above 1.0; one per neighborhood (`ratios_per_unit`), as in the contract's example;
- every National Weather Service alert count (`alert_*_count`) of 1 or more;
- forecast precipitation and snowfall (`wx_precip_mm`, `wx_snowfall_mm`) that show above 0.0;
- the forecast strongest gust (`wx_gust_max_ms`) at or above 46 mph (20.6 m/s), the gust level of the National Weather Service Boston office's Wind Advisory ("any gusts to 46-57 mph", [weather.gov/box/criteria](https://www.weather.gov/box/criteria)), the level the model bias check's storm slice already uses (`Model-Development/config/slices.csv`).

An input with no value is never named, and the list may be empty. The rule's limits are rows of `Agents/config/brief.csv`, and the inputs it may name, with the words Gemini gets for each, are `Agents/config/feature_labels.csv`.

- Chosen against: SHAP values per flag, and letting Gemini choose.
- Why: these limits only choose what the text mentions. No forecast, alert or retrain reads them, so there is nothing to calibrate, unlike #170's thresholds. Each limit is a boundary a reader already knows (a usual level, an alert in effect, any rain, a Wind Advisory). SHAP would put the model and SHAP into the agent image, a second inference path that must match the served model. Gemini choosing would need the numbers (decision 5).
- Breaks when: the feature set changes. An input missing from `feature_labels.csv` is never named; a renamed one fails no test until its label is added.

### 4. Numbers are shown with fixed decimals of the source's own value

`display = f"{value:.{d}f}"`, the critic's own formula, with `value` the source's value unrounded. Decimals: probability 2, threshold 3, ratios, rain, snow and gusts 1, alert counts 0, health metrics 2. The threshold takes 3 because at 2 a flagged probability and the threshold could show as the same number (0.096 and 0.10).

### 5. Gemini writes the prose with keys; the code puts the numbers in

Gemini gets the facts as keys (`{f1}`, `{f2}`, ...) with a label in words and no value. The code puts each fact's `display` in place of its key. A value that several flagged neighborhoods share (weather and alerts are city-wide) is one fact, so the text states it once, while each neighborhood keeps its own claim.

The prompt follows the Gemini 3 section of Google's prompting strategies page:
- the system instruction holds the role, the constraints and the output format in tagged sections;
- one worked example follows, in the same format as a real evening. It uses East Boston and Hyde Park, with facts of its own;
- then comes the evening's `<context>`;
- the `<task>` comes last. It opens with "Based on the context above" and restates the evening's hard rules.

Gemini 3 thinks before it answers, so the prompt asks for no reasoning in the text.

Before any call, the brief's fields are validated against the schema with a stand-in text. A draft that breaks it is `bad_input` and spends no call.

After each call, the code checks the text:
- every key used, no unknown key and no stray brace;
- no digit outside a key;
- it begins with "Advisory forecast for tomorrow, for human review.", so a preamble or a title fails;
- plain text: none of `<`, `>`, `*`, `_`, `~`, backtick, `#` or `|`, and no list lines;
- "not causes" when an input is named, and none of the cause words in `brief.csv`;
- every flagged neighborhood named and no other. Names are read longest first, so "West Roxbury" never counts as naming Roxbury;
- the length limit;
- the contract's rule that each number stands whole in the text.

Then the schema, then the critic. A rejected text goes back to Gemini with the next call: its own text, as it wrote it, with the reasons and a request to revise it. A critic failure that names a claim id reaches Gemini as that claim's key, since Gemini never sees claim ids.

- Chosen against: Gemini writing the numbers with the critic catching its mistakes; a template text with no model; several worked examples.
- Why:
  - A number Gemini never sees cannot be rounded or invented, so each call is spent on the words.
  - "No digit outside a key" is stricter than the contract's v1 (line 70): the text holds no number without a source.
  - #173 asks for Gemini, and the contract gives it `text` (line 13).
  - One example shows the format. Google's guidance warns that too many examples make the model copy them, and a copied name from the example fails the name check.
  - Plain text lets Slack and the map show the brief as it is.
  - Revising the rejected text keeps what already passed, where a fresh text could break a new rule.
- Breaks when: Gemini keeps writing digits, skipping keys or naming the wrong neighborhoods within the calls allowed. The brief is rejected and the VM alerts (decision 9).

### 6. Nothing is stored unless the critic passes it

D20's critic is `agents.critic.check(brief, read) -> list[str]`, where `read(uri)` returns a source file's bytes, so the critic reads each `source.file` itself (the contract: "the path is checked, not trusted"). An empty list is a pass. The service finds the module at startup with `importlib.util.find_spec`. Without it, every request answers `no_critic`, Gemini is not called and nothing is stored. A brief that passes is stored with the critic's result in the object's custom metadata: `critic` (`pass`), `critic_checked_at_utc`, `gemini_model`, `model_calls` and `service_revision`. `service_revision` is the Cloud Run revision from `K_REVISION` (Cloud Run's container contract page). It names the image, and so the code, prompt and settings that wrote the brief. This is how "the critic's result is kept beside it" (ADR-037, line 97) is met. A failing brief is never stored, so a separate result file would only ever say "pass"; failures go to the log line and the VM's alert.

- Breaks when: D20 needs to store failing results. The account's write is conditioned to `forecasts/*.brief.json`, so a separate file needs that condition widened in Terraform.

### 7. Gemini 3.8 Flash over the Vertex AI REST API, location `global`, thinking `LOW`

The model is `gemini-3.8-flash`, which Vertex AI's model versions page lists as generally available, released September 2, 2026, retiring "September 2, 2027 or later" (`gemini-2.5-flash` retired October 20, 2026). Its model page offers it pay-as-you-go at `global` and the `us` and `eu` multi-regions, not in a single region such as `us-east1`. `thinkingLevel` is `LOW`: its model page says `MINIMAL` returns a validation error and the default is `MEDIUM`, and Vertex AI's thinking page says thinking tokens are billed. No temperature is sent: Vertex AI ignores sampling parameters for Gemini 3.6 Flash and later. Output is capped at 4096 tokens a call. The call is one POST to `generateContent` through google-auth's `AuthorizedSession`, as `Model-Development/scripts/vertex_client.py` calls Vertex AI, with no SDK. Each of these is a row of `brief.csv`.

**The output cap.** It bounds thinking and the text together: Vertex AI's thinking page says `max_output_tokens` limits the total "including both thinking tokens and final output tokens". A call that reaches it while thinking stops with `MAX_TOKENS`, and its thinking is still billed. Such a call counts as a failure another call may fix.

**Retries.** A failed call is retried within the request's calls when another call may fix it: a 408, 429, 500, 502, 503 or 504 or a lost connection, which Vertex AI's retry strategy page names for a retry, or a reply cut off at the cap or with no text.
- **The waits:** the first is 5 seconds (`gemini_retry_wait_seconds`), and each next one doubles, as that page and the API errors page advise.
- **No jitter:** one caller sends one request an evening.
- **Any other error stops,** a 403 for one.

- Chosen against: Flash-Lite and Pro (Flash was chosen by the owner on 2026-12-02), and the `google-genai` SDK (a package outside the training lock for one POST).
- Breaks when: the model retires or its accepted settings change. The call fails, the status is `rejected`, and the fix is a row of `brief.csv`.

### 8. The cap: ten Gemini calls an evening, kept by the VM; at most three per request

The evening run (part 3) keeps the evening's call count in the evening's folder on the VM. It reserves the calls a request may make before it calls, and settles with the answer's `model_calls`. A lost answer keeps its reservation, so the count can only run high. `daily_pipeline` runs one at a time (`max_active_runs=1`), so the file has one writer. The agent never makes more calls than the request allows, nor more than `max_calls_per_request` (3), and a failed call counts.

- Why ten (chosen by the owner on 2026-12-02): one evening's request plus two full reruns at three calls each, and one spare.
- Breaks when: someone calls the service from outside the evening run. Only holders of `roles/run.admin` in project 2 can, and no cap counts their calls; each request is still bounded at three.

### 9. No fallback text

A brief that does not pass within its calls, or that cannot be checked (`no_critic`), is not stored, and the VM's alert says why. The forecast and its map are unaffected.

- Chosen against: a template text when Gemini fails. It would be a second writer of `text`, which the contract gives Gemini, and the critic would check two kinds of brief.

### 10. One permission for Gemini, in a custom role

The runtime account `brt-agent` gets a custom role `geminiCaller` holding only `aiplatform.endpoints.predict`, following `modelRegistrar` (`Deployment/terraform-project2/iam.tf`, lines 7 to 27), not `roles/aiplatform.user` (ADR-030). The source is the `generateContent` REST reference (`projects.locations.publishers.models.generateContent`), which "requires the following IAM permission on the model resource: aiplatform.endpoints.predict". Part 2's smoke call is the proof: a 403 names the missing permission, which then joins the role.

### 11. The Cloud Run service `brt-agent` (part 2)

Private; minimum instances 0, maximum 1; concurrency 1; 1 vCPU and 512Mi; CPU billed only while a request is served; request timeout 300 s.

- **Concurrency 1:** a request holds the instance's one shared session, the evening run sends one request at a time, and Cloud Run's general tips ask for concurrency to be set on purpose.
- **300 s** covers three calls of up to 60 s, the 5 and 10 s waits between them, and the reads.

Terraform creates it with the placeholder image and `ignore_changes`, and a script deploys it by digest, as ADR-038 decisions 6 and 7 do for serving. A deploy's smoke test is a `dry_run` request: Gemini is called and the text checked, with no critic and no write.

### 12. How the brief is evaluated and traced

Three layers, each answering its own question:

| Layer | When | What it measures |
|---|---|---|
| The offline eval set (`Agents/tests/scenarios.py`), with a fake Gemini | Every pull request, in CI | The harness, on five evenings built from the D5 fixtures: three flags with health not measured, too few graded, and measured; a quiet evening; nine flags. The prompt holds no digit outside a key, a compliant text is published and keeps the contract, and each typical mistake is caught by its own check |
| A live eval with the real Gemini (part 2) | Once before the first live brief, and after any prompt or model change | Per evening, as dry runs: a pass on the first call, the calls used, the failures per check, the tokens and the time. A person reads each text for its meaning, the one thing no check tests |
| The evening's log line (part 3 on) | Every evening | The same numbers, from `attempts` |

`attempts`, in the `brief` log line, has one record per Gemini call: its number, its result (`passed`, `gemini_error`, `checks_failed`, `schema_failed`, `critic_failed` or `critic_crashed`), the failures, the tokens, the call's time and, when rejected, the text as Gemini wrote it.

Each line also carries a `severity` and a one-line `message`, which Cloud Logging lifts into the entry. The severity is `INFO` for `published` and `dry_run`, `WARNING` for every other status, and `ERROR` for a credentials or bucket failure.

- Chosen against: a model as judge (Vertex AI's evaluation service, ADK's evaluation), a tracing service, and an agent framework's own evaluation.
- Why: the critic is deterministic (CLAUDE.md), and so is every check here; the person who reviews each brief judges its wording. One log line per request holds the whole trace, with no new service.
- Breaks when: a failure the checks do not know recurs, such as a paraphrased cause or a wrong reading of a number. Only the person who reviews the brief sees it. A new check then joins `checks.py`, and the mistake joins the eval set.

## Alternatives considered
| Option | Cost | Effort | Failure behavior |
|---|---|---|---|
| Gemini writes the numbers and the critic catches mistakes | A call spent on each rounded or invented number | Low | The contract's first "Where it breaks"; a number with no claim passes v1 |
| A template text, no model | None | Low | Not what #173 asks; the contract gives `text` to Gemini |
| SHAP values choose the associations | SHAP and the model in the agent image | High | A second inference path that must match the served model |
| The agent posts to Slack | A project 2 copy of the webhook, its writers and a grant | Low | Two copies of one secret |
| An event trigger on the forecast object | A trigger and its account | Medium | No event DAG; a second path to watch |
| `roles/aiplatform.user` for the agent | None | Low | Rejected in ADR-030: it also deletes models, trains and deploys endpoints |
| The `google-genai` SDK | A package outside the lock | Low | More to pin for one POST |
| An agent framework (ADK, LangGraph, the OpenAI Agents SDK, Pydantic AI) | A framework and its pins | Medium | The loop is one function. A framework can hide the prompt and the reply (Anthropic's "Building effective agents"), and ADK deprecates its Python template workflow agents |
| A model as judge of the text | A second model call per attempt | Medium | Not deterministic; CLAUDE.md fixes a deterministic critic |
| Tools or function calling | Calls for each tool turn, under the cap | Medium | Code computes every fact before the call; tools add a trajectory to test |
| A JSON response schema for the reply (the 3.8 Flash guide suggests one) | None | Low | The reply is one text field. A response schema stops no digit and no cause word, and the checks, the schema and the critic already decide pass or fail |
| Several candidate texts, the best kept | More calls under the cap of ten | Low | The checks decide pass or fail, so a second text adds cost, not quality |
| **This ADR** | Cloud Run at scale to zero and cents of Gemini a day (Consequences) | Medium | Each decision's "Breaks when" |

## Consequences

- Part 1 adds `Agents/` (the service, its settings, its tests, its offline eval set and its image) and its `agents` job in `ci.yml`. It creates no cloud resource.
- Part 2 adds, in project 2, the account `brt-agent`, the role `geminiCaller` and its binding, the service `brt-agent`, `run.invoker` for `airflow-vm-sa` and actAs for `ci-writer`; and in project 1 the two bucket grants of ADR-037. Kirtan, the project 2 owner, applies project 2 first: creating `geminiCaller` needs `iam.roles.create`, which no role of the project 2 admins holds (ADR-036). Prit then applies project 1, whose grants name the account. Its pull request (#216) carries the cost and the teardown commands.
- Part 3 adds the evening run's task, its call counter and its settings, and a note to the evening run's ADR (ADR-041, #205).
- D20 adds `Agents/src/agents/critic.py`. Until then no brief is published.
- Cost, estimated:
  - **Prompt size**, measured on 2026-12-04 with the example in place: the fixture evening's prompt is 5,343 characters (about 1,350 tokens), and the nine-flag evening's is 7,006 (about 1,750). A retry adds the rejected text and its failures, about 1,000 tokens at most. A text is at most 3,000 characters.
  - **Price:** Vertex AI charges for `gemini-3.8-flash` 0.75 dollars per million input tokens and 3.75 per million output tokens through December 31, 2026, then 1.50 and 7.50 from January 1, 2027 (Vertex AI's note on its introductory pricing; the pricing page itself was not read).
  - **A typical evening,** at the 2027 price: one call of about 1,400 tokens in and 1,500 out costs about 1.3 cents, about 5 dollars a year.
  - **The worst case:** the output cap bounds thinking and the text together (decision 7). A call that used its whole 4096-token cap on 3,000 tokens in costs about 3.5 cents, so ten calls cost at most about 35 cents in one evening.
  - The log line's token counts (with `thoughtsTokenCount`) from part 2's live eval replace this estimate. Cloud Run at scale to zero costs nothing idle.
- The brief's associations and health come from fixed rules, so two runs on the same inputs build the same claims; only the words differ.

## Where it breaks

- **Causal wording in other words.** The cause-word list catches "because", "due to" and the like; a paraphrase such as "is behind the flag" passes it, and the critic does not check wording (the contract, line 91). The prompt forbids it, and a person reviews every brief.
- **A lost answer** after the write: the VM alerts a failure for a stored brief (decision 1).
- **A Gemini outage** or a model retired early: every request is `rejected`, the forecast and the map are unaffected, and the alerts say so each evening.
- **The window.** If the contract's owner wants 7 days, `monitoring_window` changes and every brief after quotes the 7-day window.

## Revisit when

- D20 lands, or needs to store a failing result (decision 6).
- `gemini-3.8-flash` nears retirement, its price changes, or the smoke call's token counts exceed the estimate.
- The monitoring contract names the brief's window (decision 2).
- The feature set or the alert types change (decision 3).
- The call counter reaches the cap on ordinary evenings (decision 8).
- The live eval or the evening logs show a low first-call pass rate: first the prompt, then `gemini_thinking_level` `MEDIUM`, each by a reviewed pull request (decision 12).
