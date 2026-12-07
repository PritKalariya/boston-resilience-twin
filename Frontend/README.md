# Frontend

Crestlo, the forecast map page of Boston Resilience Twin (#172), with six tabs on live data (#239): Home, Map, Brief, History, Model health and Research. The public web service `brt-web` serves it at `/`, beside the three routes it reads: `GET /forecasts/{date}`, `GET /briefs/{date}` and `GET /history`. This page is for a teammate or grader who has the repository. Nothing here needs our Google Cloud projects.

- [What it shows](#what-it-shows)
- [How it works](#how-it-works)
- [Run it locally](#run-it-locally)
- [Tests](#tests)
- [Rebuild the boundaries](#rebuild-the-boundaries)
- [Deploying](#deploying)
- [Credits and licenses](#credits-and-licenses)
- [Limits](#limits)

## What it shows

A surge is a day when a neighborhood gets far more 311 requests about snow and ice, or about trees, than usual for that time of year (the frozen label rule, ADR-027).

**The app bar** holds the Crestlo logo, the six tabs and the date controls. The logo's C, on its own dark ground, links to Home and is the browser-tab icon. The tabs follow the WAI-ARIA tabs pattern: the arrow keys, Home and End move between them. The link's hash names the tab (`#map`, `#brief`, `#history`, `#health`, `#research`), so a link opens it, and a new date keeps it. The bare address opens Home. A link with a date and no tab (`?date=2026-11-26`) opens the map, as every dated link did before Home, and gains `#map`; Home on a dated link is `#home`. Home, History and Model health do not change with the date, so the date controls step aside on those three.

**Advisory only.** The map's panel and Home say "A person reviews every recommendation. Official warnings come from the City of Boston and the National Weather Service." No tab calls a forecast or an alert an official warning.

### Home

The site's first page, for someone who has never heard of it:
- **The band**, on the logo's dark ground: the logo, "Tomorrow's storm-related 311 surges, forecast the evening before", what Crestlo does in two short paragraphs, and two buttons, "Open the map" and "Read the brief".
- **Latest forecast:** the forecast the map loads, with its date, "N of 24 neighborhoods flagged", the flagged names (on a quiet day, the highest chance), the map's note when it is today's because tomorrow's is not published yet, and "Open the map". Without a forecast, the map's own reason.
- **What Crestlo does:** forecasts every evening, explains each flag, and checks itself, in plain words.
- **On this site:** one line and a link for each tab.
- **Data** with its credits, **Built by** (Punith, Prit, Srikar, Alekhya, Piyush and Kirtan, for IE7374 MLOps at Northeastern University, Fall 2026) with a link to the repository, and the advisory note.

Everything on Home is static text in `index.html` except the latest-forecast card.

### Map

For one forecast date:

- **A side panel** with the date, how many of the 24 neighborhoods are flagged, the flagged names highest first with "View all N flagged neighborhoods", and when the forecast was issued (Boston time). Under it come the legend, the ranked list, the advisory note, a line with the model version (the rows' `model_version`: the Vertex AI registry version id, or `0` for a model trained locally), the training run (`model_run_id`) and the data version (`data_version`, the sha256 of the evening's manifest), shortened, and the credits.
- **The map**, each neighborhood in one of three warm colors, set by the threshold the rows carry:

  | Level | Chance of a surge | On the map |
  |---|---|---|
  | Flagged | at or above the threshold (`prediction` 1) | crimson, dark outline, a pulsing marker |
  | Below flag threshold | from half the threshold up to it | orange |
  | Low | under half the threshold | pale peach |

  The legend prints the cut-offs from the threshold: 9.6% and 4.8% for the D5 fixture. Each neighborhood's name sits inside its shape where it fits without touching another, and more names appear as the map zooms in (`labels.mjs`).
- **The ranked list** of all 24 neighborhoods, highest chance first, each with its chance, a bar, and a "Flagged" tag when it is. A bar is full at twice the threshold, or at the day's highest chance when that is higher, and a tick on every bar marks the threshold.
- **The list and the map point at each other.** Hovering over or tabbing to a row outlines its neighborhood and opens its tooltip, and hovering over a neighborhood highlights its row. Clicking either flies the map to the neighborhood and opens a card with its chance and status. The corner buttons zoom, and the last one shows all of Boston again.

**Which date.** A link can name one (`?date=2026-11-26`), and the date box and the arrows change it. Without one the page shows tomorrow on the Boston calendar, wherever the viewer is. Until the evening run (18:05 Boston time, ADR-041) has published tomorrow's forecast, it shows today's with a note that says so.

**When a date cannot be shown**, a card in the side panel says why, in place of the summary, the legend and the list, and the map shows the neighborhoods in gray. When the date came from a link or a choice, the card's button, "Show the latest forecast", goes back to the default view. The card's message:

| `GET /forecasts/{date}` answers | The page says |
|---|---|
| 404, for tomorrow | The forecast for (date) is not published yet. The evening run makes it after 6:05 PM Boston time. |
| 404, for today or earlier | There is no forecast for (date). Forecasts exist only for days the evening run ran. |
| 404, for a later day | There is no forecast for (date) yet. Forecasts are made one evening ahead. |
| 422, or a link whose date is not a date (never sent) | "(text)" is not a date. Pick one with the date control, or end the link with ?date=YYYY-MM-DD. |
| 500 or 502 | The forecast service could not read the forecast for (date) (error 502). Try again in a few minutes. |
| No answer | The forecast service could not be reached, so the forecast for (date) cannot be shown. Try again later. |
| 200, but rows that break the [forecast file contract](../docs/contracts/forecast-file.md) | The forecast for (date) cannot be shown: (the reason, for example `23 rows, not 24`). |

### Brief

The agent's brief for the date the map shows ([agent brief contract](../docs/contracts/agent-brief.md)), from `GET /briefs/{date}`:

- **In plain words,** first, for a reader who does not know the model's terms: how many neighborhoods are flagged and for which day, the highest chances and the chance at which a neighborhood is flagged, what goes with the flags (the alerts, rain or snow in inches, gusts in mph, and where storm requests have been above usual), how the model is doing, and that a person reviews every recommendation. The page writes it from the brief's own numbers, as the cards show them, so it says no number the brief and the forecast do not hold. It never says F1 or recall, and it calls no number good or bad: that line would be a threshold, and those are #170's. The agent's text stays as written, below it.
- **What the agent wrote**, advisory and for human review. Each number in the text is tied to the claim that gives its source: hovering over or tabbing to it shows what it is, its exact value, and the file and column it comes from. A number no claim covers is marked.
- **The model health the brief copied:** the F1 score, surges caught and the fairness gap over 30 days, or why each has no value yet.
- **One card per flagged neighborhood,** with its chance as the map prints it and the inputs the brief names with the flag. The inputs go with the flag in the model's data; they are not its causes.
- **Where each number comes from:** the table of claims, under a line that says whether every number in the text has a source and every claim is in the text.

A brief written for another run of the forecast (another model, data or set of flagged neighborhoods) carries a warning that its numbers may not match the map. With no brief, the tab says why: the briefs start with the forecast for Monday, December 7, 2026; after that, a missing brief may still be on its way, or the critic did not pass it.

### History

- **Forecasts so far:** a card for each of the last 30 evening forecasts since the live run began (2026-12-05), newest first, with how many neighborhoods were flagged and the highest chance. A card opens its date on the map.
- **Storm requests a day,** from the [history file](../docs/contracts/history-file.md) that the evening run rebuilds each evening from its final labels: the city's snow, ice and tree requests each day against the usual level for the time of year, and under it how many of the 24 neighborhoods were in surge, over 12 months, 5 years or every year since 2016. The pointer or the arrow keys show one day's numbers.
- **The biggest days** of the chosen range, by neighborhoods in surge.
- **Surge days by neighborhood,** year by year, as a table colored in steps, with each row's total.

The line over the chart names the first and last day, the evening that wrote the file, and its data version. The last day is the newest with final labels, two days or more before that evening. Until an evening has written the file, the tab says the history appears after the next evening run.

### Model health

How the model is doing over its last 30 days of graded forecasts, as each evening's brief reports it. The brief copies three numbers from the monitor workflow's latest check: the F1 score, surges caught (recall) and the fairness gap, the difference in surges caught between higher- and lower-poverty neighborhoods.

- **In plain words,** first, from the newest brief: surges caught as "about 7 in 10", the F1 score as a score out of 1 that counts surges caught and false alarms together, and the fairness gap as a difference where 0 means none; or, while a number has no value, that it is not known yet and why. Then how a forecast is checked. The Brief tab's box says the same about the model.
- **The newest brief's three numbers.** A number not measured yet says why. A forecast is graded 48 hours after its day, once that day's 311 labels are final, and each number needs at least 5 surge days among the last 30 days' graded forecasts (the fairness gap, 5 in each poverty group). Until then the briefs carry "insufficient data", and the tab says so.
- **The last 30 evenings:** one row per brief, newest first, with the three numbers as they stood that evening and the model version. A row's date opens that brief.
- **How the loop works:** forecast, grade, monitor, decide, retrain, promote, with a person reviewing every recommendation.

### Research

Future work, not part of the forecast: the experiment of 2026-12-06 that asked whether a graph neural network that reads each neighborhood's neighbors would forecast better than today's model. The tab reads `research.json`, a fixed copy of that experiment's results: the answer in four numbers, a map of where the network did better, every version on 2024 and on the test days, how the network works, and what it means.

**Layout and motion, on every tab:**
- **Wide screens:** from 900 px wide, the map's side panel sits beside the map, and the other tabs are pages over it.
- **Narrow screens:** below 900 px the page is one column, and the map's list shows its first six rows until "Show all 24 neighborhoods" opens it. Wide tables scroll sideways inside their box.
- **Loading:** gray placeholders shimmer where the text will be.
- **Arrival:** the rows slide in one after another and the bars grow.
- **Reduced motion:** all of it, the map's flights included, stops for a reader whose system asks for reduced motion.

## How it works

| File | What it is |
|---|---|
| `index.html` | The page: the app bar with the logo, the tabs and the date controls, and one panel per tab, Home's text included. It loads Leaflet 1.9.4 from unpkg with its integrity hashes, so the browser refuses a file that differs from the one pinned |
| `styles.css` | Layout, colors and motion for every tab. Below 900 px wide the page is one column |
| `forecast.mjs` | The map's data rules, with no DOM and no map library: loading `GET /forecasts/{date}`, checking the rows, the levels, the bars and every date and number the map prints |
| `insights.mjs` | The other tabs' rules, with no DOM: which tab a link opens, Home's latest-forecast card, the brief's checks, claims and cards, Model health from the briefs, the history file's checks, ticks and tables, the evenings to read, and the research results |
| `labels.mjs` | Where the map names each neighborhood, and which names fit at the current zoom |
| `map.mjs` | Draws the map, the legend, the list and the cards from what `forecast.mjs` returns, and wires the date controls, the hover sync and the fly-to |
| `views.mjs` | The tabs: the hash, the keys, and which panel shows |
| `home.mjs`, `brief.mjs`, `history.mjs`, `charts.mjs`, `health.mjs`, `research.mjs` | Draw Home's latest-forecast card and the Brief, History (its chart and heatmap in `charts.mjs`), Model health and Research tabs from what `insights.mjs` returns |
| `crestlo-logo.png`, `crestlo-mark.png` | The Crestlo logo for Home's band (560 by 427 px), and its C alone for the app bar, the browser-tab icon and the phone home-screen icon (180 by 180 px). Both were cut from the team's 1600 px logo image on 2026-12-07, with the background flattened to #103335, the color Home's band uses, so the image has no visible edge |
| `research.json` | The research experiment's results, a fixed copy (below) |
| `neighborhoods.geojson` | The 24 neighborhood boundaries, simplified ([below](#rebuild-the-boundaries)) |
| `tools/build_boundaries.py` | Rebuilds `neighborhoods.geojson` |
| `tests/` | Node's built-in test runner: the rules of every tab and the files the page ships |

- **One origin.** The page and its three routes come from the same service, so the page fetches `forecasts/<date>`, `briefs/<date>` and `history` relative to itself and needs no CORS. `Serving/Dockerfile` copies this folder into the image, and `Serving/Dockerfile.dockerignore` leaves out this README, `tests/` and `tools/`, so only the page's own files are served, `research.json` included.
- **What each tab reads.** Each tab loads the first time it shows. The map reads one forecast, and the Brief one brief. History reads at most the last 30 evenings' forecasts and the history file (about 100 KB in December 2026, growing about 11 KB a year). Model health reads at most the last 30 evenings' briefs, and Research its one file. `brt-web` serves all of it from the data bucket's `forecasts/`, the one prefix it may read (ADR-038 decision 4), by name: it never lists files.
- **Strict rows.** The map shows one date, one threshold and one model for all 24 rows, so it refuses rows that break the contract: not exactly the 24 neighborhoods of the boundary file, a neighborhood twice, rows that disagree on the date, the threshold, the model, the data version or the issue time, an `as_of` that is not the evening before, or a `prediction` that disagrees with `probability >= threshold` (the contract's `>=`: the fixture's Mattapan, exactly on the threshold, is flagged).
- **Strict files.** The brief, the history file and the research file are checked before a tab shows them (`briefProblem`, `historyProblem` and `researchProblem` in `insights.mjs`). A file that fails says why, instead of showing numbers the page cannot trust.
- **Printed chances.** One decimal, or more when one would put a value on the wrong side of a printed cut-off: the fixture's Hyde Park, 0.0958 against the threshold 0.096, prints 9.58%, not 9.6%.
- **Colors.** One warm ramp for the map, pale peach to orange to crimson (`LEVEL_COLORS` in `forecast.mjs`; `styles.css` repeats them and a test holds the two equal). The levels differ in lightness, so they read in grayscale and with any color vision: under simulated deuteranopia the closest pair still differs by 17 on the OKLab scale, where 8 is the usual floor. A flagged neighborhood also has a dark outline and a pulsing marker on the map and "Flagged" in the list, so the flag never rests on color alone. History's and Research's colors were checked with the same palette validator, and every chart has its numbers in words or a table beside it.
- **Every text with `textContent`.** No script writes HTML (a test checks), so nothing in a brief or a file can inject markup.
- **Motion.** CSS animations only: the shimmer, the entrances, the growing bars and the pulses. The fly-to is Leaflet's own `flyToBounds`. Under `prefers-reduced-motion: reduce` every animation jumps to its end and the map moves without flying.
- **Hover outlines.** The outline of the hovered or picked neighborhood is a copy drawn in a map pane of its own. A shape moved in the page while the pointer is on it stops hearing the pointer leave, so the colored shapes never move during a hover.
- **The map tiles.** OpenStreetMap's standard tiles, grayed and faded on each tile by `styles.css` so the forecast colors carry the map. CARTO's light basemap was the first choice, but it now needs an API key: tested on 2026-12-03, every tile without one reads "API KEY REQUIRED", and a key would sit in this public repository. OpenStreetMap's [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) allows light use like this page's, with the "© OpenStreetMap contributors" credit on the map.
- **Without Leaflet** (unpkg blocked or down), the page still shows the date, the legend and the list, and says the map could not be loaded.
- **Research's file.** `research.json` holds only the experiment's results: scores for each version and neighborhood, the neighborhoods' surge counts on the test days, and the links between neighborhoods. The experiment's code stays outside the repository, because it needs PyTorch, which no image here has, so the file changes only by a reviewed PR.

## Run it locally

Both ways need Docker only, serve the contract fixtures in `docs/contracts/fixtures/forecasts/` and call no Google Cloud service. Leaflet and the map tiles come from the internet, so the browser needs a connection.

**With D7's serve profile, the full service.** Make a model folder and start the `serve` profile as in the Serving README's [Run it locally without our cloud](../Serving/README.md#run-it-locally-without-our-cloud), steps 1 and 2, then open:

- <http://127.0.0.1:8081/?date=2026-11-26>: the fixture's forecast (below).
- <http://127.0.0.1:8081/?date=1999-01-01>: a card with "There is no forecast for Friday, January 1, 1999. Forecasts exist only for days the evening run ran." and a "Show the latest forecast" button, over the neighborhoods in gray.
- <http://127.0.0.1:8081/>: Home. Its latest-forecast card, like the map at `#map`, looks for tomorrow on the Boston calendar. The fixtures hold no such date, so both say tomorrow's forecast is not published yet.

Stop it with `docker compose --profile serve down serving`.

**The page alone, while working on it.** The web routes need no model, so the serving image's `app` stage serves the page and the fixtures. Mounting `Frontend/` shows each edit on a reload. From the repo root:

```bash
docker build --target app -f Serving/Dockerfile -t brt-serving:app .
docker run --rm -d --name brt-page -p 127.0.0.1:8082:8080 -e SERVING_ROUTES=web \
  -v "$PWD/docs/contracts/fixtures/forecasts:/app/forecasts:ro" -v "$PWD/Frontend:/app/frontend:ro" \
  brt-serving:app python -m serving
```

Open <http://127.0.0.1:8082/?date=2026-11-26>, and stop it with `docker stop brt-page`.

At `?date=2026-11-26`, on the fixtures:
- **Home** (`?date=2026-11-26#home`) shows the logo band and the card "Forecast for Thursday, November 26", "3 of 24 neighborhoods flagged" and "Dorchester, Roxbury and Mattapan".
- **The side panel** shows "Forecast for Thursday, November 26", "3 of 24 neighborhoods flagged", "Dorchester, Roxbury and Mattapan" and "Issued Wednesday, November 25, 6:41 PM, Boston time".
- **The list** starts with Dorchester 18.7%, Roxbury 14.2% and Mattapan 9.6%, all three flagged, then Hyde Park 9.58%, which is not flagged.
- **The legend** gives Flagged "9.6% or more", Below flag threshold "4.8% to under 9.6%" and Low "under 4.8%".
- **Clicking Dorchester** opens a card with "18.7% chance" and "Flagged at 9.6% or more".
- **Brief** shows the fixture brief: "Forecast for Thursday, November 26, 2026, written the evening before · Model version 1 · Data 7ea796239d55", then In plain words, starting "3 of Boston's 24 neighborhoods are flagged for Thursday, November 26.", cards for Dorchester, Roxbury and Mattapan, and "Every number in the text has a source, and every claim is in the text."
- **History** says "No evening forecast to show yet." (the fixtures hold no forecast from 2026-12-05 on), then draws the history fixture's seven days: "From Nov 16, 2026 to Nov 22, 2026 · Updated the evening of Nov 25, 2026 · Data 7ea796239d55".
- **Model health** says "No model health to show yet": it reads the briefs from 2026-12-07 on, and the fixtures hold only 2026-11-26's.
- **Research** shows the shipped results, starting "Promising, not proven: the network did better on the test days, but not on 2024, the year that picks the model."

The second way was run on 2026-12-07 (#239) on these fixtures, and again on a copy of the bucket's `forecasts/` that held the live forecasts of December 5 to 7, the brief of December 7 and a history file that `Data-Pipeline/scripts/history_file.py` built from the December 6 manifest's labels. Both runs used headless Edge at 1440 by 900, and the live copy also at 1180, 1024 and 900 px and at phone widths (390 and 360 px). The checks covered:
- every tab, opened from its link and by the arrow keys;
- Home first at the bare address, a dated link opening the map, the logo back to Home, and Home's latest-forecast card (today's, December 7, with the note that tomorrow's is not published yet);
- the map's default date, and a date with 12 neighborhoods flagged;
- the brief before the first brief and for a date with no forecast, and the In plain words box first on Brief and Model health;
- History's 12-month and all-years ranges, a forecast card opening its date on the map, and Model health's row link to its brief;
- the tabs and the date controls never overlapping from 900 px up, the six tabs fitting at 390 and 360 px, and no sideways scroll at phone width.

No script error occurred. The only failed requests were the 404 answers for dates the files do not hold, which the tabs report as above.

## Tests

From the repo root, as the `frontend` job of [`ci.yml`](../.github/workflows/ci.yml) runs them (runbook, [CI](../docs/runbook/tests-and-ci.md#ci)): Node 26 LTS pinned by digest, the checkout read-only, no network.

```bash
docker run --rm --network none -v "$PWD:/repo:ro" -w /repo \
  node:26.14.0-slim@sha256:0266f6c9d930c7e62881a56f737231ea23fc02b0e96703da0784a09032f71389 \
  node --test --experimental-test-coverage --test-coverage-include='Frontend/*.mjs' \
  --test-coverage-lines=70 'Frontend/tests/*.test.mjs'
```

With Node 22.8 or later installed, the same `node --test ...` line runs on the host.

- **`tests/forecast.test.mjs`** loads forecasts through a stand-in for the web service. It covers:
  - the D5 fixture: 24 rows, its date, threshold and model version, 3 flagged, and the order, levels and printed chances;
  - a missing date and its three messages;
  - a date that is not a date;
  - a 500, a 502, no answer, and a 200 that is not JSON;
  - each contract break listed above;
  - the fallback to today's forecast;
  - tomorrow on the Boston calendar across midnight and both clock changes;
  - the printed chances near the cut-offs;
  - the bars' full width and threshold tick, on a quiet day and a storm day;
  - the legend's names and ranges, the card titles and the threshold label.
- **`tests/insights.test.mjs`** checks the other tabs' rules:
  - the tabs: which a link opens (Home first, the map for a dated link), the hash each writes, and the arrow keys, Home and End;
  - Home's latest-forecast card: a forecast, today's with the map's note, a quiet day, and no forecast;
  - the brief, on the contract's example brief and its forecast: the claims, their sources and hovers, the check line, the cards, the model health, every contract break, a brief written for another run, and each way it can fail to load;
  - In plain words, on the example brief word for word and on made-up briefs: one flag, four and six, a quiet day with the highest chance shared or not, every alert kind, amounts and counts that differ between neighborhoods, a ratio shown as 1.0 left out, and every model health case, surges caught from none to every one;
  - the input words a brief can name, against `Agents/config/feature_labels.csv` and the feature catalog's days;
  - Model health: the last 30 evenings since the first brief, loading them with missing and failed briefs, the rows, and the empty view;
  - History, on the history contract's example and a made-up two-year history: every contract break, loading `/history`, the ranges and ticks, a day's hover card, the biggest days, the heatmap, and the last 30 evenings of forecasts.
- **`tests/labels.test.mjs`** checks where each neighborhood's name goes and which names fit.
- **`tests/research.test.mjs`** checks the research file's shape, the shipped `research.json` included, and the Research tab's classes, comparisons, numbers, chart and plain-words answer.
- **`tests/page.test.mjs`** checks the files the page ships:
  - the boundaries are the contract's 24 neighborhoods (the `unit` list in [`forecast-row.schema.json`](../docs/contracts/schemas/forecast-row.schema.json)), every ring is closed and inside Boston, and the file is small;
  - Leaflet is the only outside file, with integrity hashes;
  - the Open-Meteo attribution is on the page, and the advisory note on the map and on Home;
  - Home names the team in its order, and the two logo files are PNGs under 40 KB and 12 KB;
  - every local file the page loads exists;
  - no script writes HTML;
  - each tab names its panel, and each panel its tab;
  - the level colors in `styles.css` are the map's;
  - the page asks the three routes that `Serving/src/serving/app.py` serves.

The command fails below 70 percent line coverage of the page's modules that the tests load: `forecast.mjs`, `insights.mjs` and `labels.mjs`, where the rules live. `map.mjs` and the tabs' drawing modules draw on the map and the DOM, which Node does not have, so the local run above is their check. Run on 2026-12-07 (#239), all 87 tests passed, with 99.9 percent line coverage of the three modules.

## Rebuild the boundaries

`neighborhoods.geojson` is the data pipeline's static layer `neighborhoods_by_tract20`: the 24 neighborhoods the model forecasts, each made of whole 2020 census tracts (ADR-004), simplified together so that neighbors keep one shared edge, with no crack or overlap, and rounded to about 1 m. No point moves more than about 8 m, about 2 pixels at the page's closest zoom, and the file is about 71 KB against about 327 KB for the source GeoJSON. Rebuild it only when that layer or the contract's unit list changes.

It needs Python 3.12 with `Data-Pipeline/requirements.txt` (geopandas, shapely 2.2). From the repo root:

```bash
dvc pull Data-Pipeline/data/interim/static/neighborhoods_by_tract20.parquet
python Frontend/tools/build_boundaries.py
git diff --stat Frontend/neighborhoods.geojson
```

- **The first command** fetches the one input file from the DVC remote. That takes the team's read access. Without it, the data pipeline's `ingest_static_layers` stage builds the file from the public source (Data Pipeline README, [Get the raw data](../Data-Pipeline/README.md#get-the-raw-data)).
- **The second** prints `wrote <repo>/Frontend/neighborhoods.geojson: 24 neighborhoods, 7880 points down to 3285, 70773 bytes`. It writes nothing and exits 1 with the reason when:
  - the names are not the contract's 24 units;
  - a shape is empty or invalid;
  - two neighborhoods overlap or stop sharing an edge;
  - a hole opens inside the city.
- **The third:** the same input gives the same bytes, so an empty diff means nothing changed.

All three were run on 2026-12-03.

## Deploying

A merge to `main` that changes `Frontend/` deploys the page: the `Deploy` workflow ([`deploy.yml`](../.github/workflows/deploy.yml), ADR-042) rebuilds the serving image, which copies these files, and moves both services to it after a smoke test. That smoke test calls `/health` on `brt-web` but does not load the page, so run the page locally before merging. The service URLs and the commands that check a deploy, the brief and history routes included, are in the runbook's [Check a deploy](../docs/runbook/serving.md#check-a-deploy).

## Credits and licenses

- **Weather inputs:** Open-Meteo.com, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The page credits "Weather data by Open-Meteo.com" with the forecast provider, NOAA NCEP GFS (a U.S. government work), as `Data-Pipeline/scripts/open_meteo.py` and `docs/data/open-meteo.csv` do.
- **Neighborhood boundaries:** Boston Planning Department, Analyze Boston, PDDL (`Data-Pipeline/config/static_layers.csv`).
- **Map tiles:** © OpenStreetMap contributors, data under the ODbL, served under OpenStreetMap's tile usage policy.
- **Leaflet 1.9.4:** BSD 2-Clause.
- **The Crestlo logo:** the team's own, made for the Expo (#181).

## Limits

- **Model health shows the briefs' three numbers only.** `brt-web` reads nothing outside `forecasts/` (ADR-038 decision 4), so the page cannot show the monitoring files themselves: the 7-day window, false alarms, drift and the retrain decisions. They stay with the monitor workflow and the team's alerts ([Monitoring/README.md](../Monitoring/README.md)).
- **The history follows the evening run.** The file is rebuilt each evening from that evening's final labels, so its last day is two days or more before the evening, and it stays as the last evening left it when a run fails before `write_history`.
- **At most 30 evenings.** History's cards and Model health's table read the last 30 evenings, so one visit reads a few dozen small files.
- **Research is a fixed copy** of one run on 2026-12-06, on one laptop. It is not part of the forecast, and nothing reruns it.
- **Outside services.** The page needs unpkg for Leaflet and OpenStreetMap for the tiles. Without Leaflet it falls back to the list; without the tiles it shows the neighborhoods on a blank background.
- **A rerun replaces the forecast file** (forecast file contract, "Where it breaks"). The page reads the file again on each load, so a reload shows the new rows.
