# Frontend

The forecast map page of Boston Resilience Twin (#172): each neighborhood's chance of a surge in storm-related 311 requests, on a map of Boston. The public web service `brt-web` serves it at `/`, beside the forecast rows it reads from `GET /forecasts/{date}`. This page is for a teammate or grader who has the repository. Nothing here needs our Google Cloud projects.

- [What it shows](#what-it-shows)
- [How it works](#how-it-works)
- [Run it locally](#run-it-locally)
- [Tests](#tests)
- [Rebuild the boundaries](#rebuild-the-boundaries)
- [Deploying](#deploying)
- [Credits and licenses](#credits-and-licenses)
- [Limits](#limits)

## What it shows

A surge is a day when a neighborhood gets far more 311 requests about snow and ice, or about trees, than usual for that time of year (the frozen label rule, ADR-027). For one forecast date the page shows:

- **A top bar** with **the forecast date**, a pill with how many of the 24 neighborhoods are flagged, **the model version** (the forecast rows' `model_version`: the Vertex AI registry version id, or `0` for a model trained locally) and when it was issued (Boston time), beside the date controls.
- **A full-screen map** with each neighborhood in one of three warm colors, set by the threshold the same rows carry:

  | Level | Chance of a surge | On the map |
  |---|---|---|
  | Flagged | at or above the threshold (`prediction` 1) | crimson, dark outline, a pulsing marker |
  | Near the threshold | from half the threshold up to it | orange |
  | Low | under half the threshold | pale peach |

  The legend prints the cut-offs from the threshold: 9.6% and 4.8% for the D5 fixture.
- **A ranked list** of all 24 neighborhoods, highest chance first, each with its chance, a bar, and "Flagged" with a pulsing dot when it is. A bar is full at twice the threshold, or at the day's highest chance when that is higher, and a tick on every bar marks the threshold.
- **The list and the map point at each other.** Hovering over or tabbing to a row outlines its neighborhood and opens its tooltip, and hovering over a neighborhood highlights its row. Clicking either flies the map to the neighborhood and opens a card with its chance and status. The corner button flies back to the whole city.
- **Under the list,** the training run (`model_run_id`) and the data version (`data_version`, the sha256 of the evening's manifest), shortened.
- **The advisory-only note** ("A person reviews every recommendation. Official warnings come from the City of Boston and the National Weather Service.") in the top bar, and **the credits**, including "Weather data by Open-Meteo.com (CC BY 4.0)", along the bottom.

**Layout and motion:**
- **Wide screens:** from 900 px wide, the panels float over the map on frosted glass.
- **Narrow screens:** below 900 px the page is one column, and the list shows its first six rows until "Show all 24 neighborhoods" opens it.
- **Loading:** gray placeholders shimmer where the forecast's text will be.
- **Arrival:** the badges and rows slide in one after another and the bars grow.
- **Reduced motion:** all of it, the map's flights included, stops for a reader whose system asks for reduced motion.

**Which date.** A link can name one (`?date=2026-11-26`), and the date box and the arrows change it. Without one the page shows tomorrow on the Boston calendar, wherever the viewer is. Until the evening run (18:05 Boston time, ADR-041) has published tomorrow's forecast, it shows today's with a note that says so.

**When a date cannot be shown**, a card in the middle of the map says why. It takes the place of the summary, the legend and the list, and the map shows the neighborhoods in gray. When the date came from a link or a choice, the card's button, "Show the latest forecast", goes back to the default view. The card's message:

| `GET /forecasts/{date}` answers | The page says |
|---|---|
| 404, for tomorrow | The forecast for (date) is not published yet. The evening run makes it after 6:05 PM Boston time. |
| 404, for today or earlier | There is no forecast for (date). Forecasts exist only for days the evening run ran. |
| 404, for a later day | There is no forecast for (date) yet. Forecasts are made one evening ahead. |
| 422, or a link whose date is not a date (never sent) | "(text)" is not a date. Pick one with the date control, or end the link with ?date=YYYY-MM-DD. |
| 500 or 502 | The forecast service could not read the forecast for (date) (error 502). Try again in a few minutes. |
| No answer | The forecast service could not be reached, so the forecast for (date) cannot be shown. Try again later. |
| 200, but rows that break the [forecast file contract](../docs/contracts/forecast-file.md) | The forecast for (date) cannot be shown: (the reason, for example `23 rows, not 24`). |

## How it works

| File | What it is |
|---|---|
| `index.html` | The page. It loads Leaflet 1.9.4 from unpkg with its integrity hashes, so the browser refuses a file that differs from the one pinned |
| `styles.css` | Layout, colors and motion. Below 900 px wide the page is one column |
| `forecast.mjs` | The data rules, with no DOM and no map library: loading `GET /forecasts/{date}`, checking the rows, the levels, the bars and every date and number the page prints |
| `map.mjs` | Draws the map, the legend, the list and the cards from what `forecast.mjs` returns, and wires the date controls, the hover sync and the fly-to. All text goes in with `textContent`, never as HTML |
| `neighborhoods.geojson` | The 24 neighborhood boundaries, simplified ([below](#rebuild-the-boundaries)) |
| `tools/build_boundaries.py` | Rebuilds `neighborhoods.geojson` |
| `tests/` | Node's built-in test runner: the data loading and the files the page ships |

- **One origin.** The page and `/forecasts/{date}` come from the same service, so the page fetches `forecasts/<date>` relative to itself and needs no CORS. `Serving/Dockerfile` copies this folder into the image, and `Serving/Dockerfile.dockerignore` leaves out this README, `tests/` and `tools/`, so only the page's own files are served.
- **Strict rows.** The page shows one date, one threshold and one model for all 24 rows, so it refuses rows that break the contract: not exactly the 24 neighborhoods of the boundary file, a neighborhood twice, rows that disagree on the date, the threshold, the model, the data version or the issue time, an `as_of` that is not the evening before, or a `prediction` that disagrees with `probability >= threshold` (the contract's `>=`: the fixture's Mattapan, exactly on the threshold, is flagged).
- **Printed chances.** One decimal, or more when one would put a value on the wrong side of a printed cut-off: the fixture's Hyde Park, 0.0958 against the threshold 0.096, prints 9.58%, not 9.6%.
- **Colors.** One warm ramp, pale peach to orange to crimson (`LEVEL_COLORS` in `forecast.mjs`; `styles.css` repeats them and a test holds the two equal). The levels differ in lightness, so they read in grayscale and with any color vision: under simulated deuteranopia the closest pair still differs by 17 on the OKLab scale, where 8 is the usual floor. A flagged neighborhood also has a dark outline and a pulsing marker on the map and "Flagged" in the list, so the flag never rests on color alone.
- **Motion.** CSS animations only: the shimmer, the entrances, the growing bars and the pulses. The fly-to is Leaflet's own `flyToBounds`. Under `prefers-reduced-motion: reduce` every animation jumps to its end and the map moves without flying.
- **Hover outlines.** The outline of the hovered or picked neighborhood is a copy drawn in a map pane of its own. A shape moved in the page while the pointer is on it stops hearing the pointer leave, so the colored shapes never move during a hover.
- **The map tiles.** OpenStreetMap's standard tiles, grayed and faded on each tile by `styles.css` so the forecast colors carry the map. CARTO's light basemap was the first choice, but it now needs an API key: tested on 2026-12-03, every tile without one reads "API KEY REQUIRED", and a key would sit in this public repository. OpenStreetMap's [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) allows light use like this page's, with the "© OpenStreetMap contributors" credit on the map.
- **Without Leaflet** (unpkg blocked or down), the page still shows the date, the legend and the list, and says the map could not be loaded.

## Run it locally

Both ways need Docker only, serve the D5 forecast fixture (`docs/contracts/fixtures/forecasts/2026-11-26.parquet`) and call no Google Cloud service. Leaflet and the map tiles come from the internet, so the browser needs a connection.

**With D7's serve profile, the full service.** Make a model folder and start the `serve` profile as in the Serving README's [Run it locally without our cloud](../Serving/README.md#run-it-locally-without-our-cloud), steps 1 and 2, then open:

- <http://127.0.0.1:8081/?date=2026-11-26>: the fixture's forecast (below).
- <http://127.0.0.1:8081/?date=1999-01-01>: a card with "There is no forecast for Friday, January 1, 1999. Forecasts exist only for days the evening run ran." and a "Show the latest forecast" button, over the neighborhoods in gray.
- <http://127.0.0.1:8081/>: tomorrow on the Boston calendar. The fixtures hold no such date, so the message says tomorrow's forecast is not published yet.

Stop it with `docker compose --profile serve down serving`.

**The page alone, while working on it.** The web routes need no model, so the serving image's `app` stage serves the page and the fixture. Mounting `Frontend/` shows each edit on a reload. From the repo root:

```bash
docker build --target app -f Serving/Dockerfile -t brt-serving:app .
docker run --rm -d --name brt-page -p 127.0.0.1:8082:8080 -e SERVING_ROUTES=web \
  -v "$PWD/docs/contracts/fixtures/forecasts:/app/forecasts:ro" -v "$PWD/Frontend:/app/frontend:ro" \
  brt-serving:app python -m serving
```

Open <http://127.0.0.1:8082/?date=2026-11-26>, and stop it with `docker stop brt-page`.

At `?date=2026-11-26`:
- **The top bar** shows "Thursday, November 26, 2026", "3 of 24 neighborhoods flagged", "Model version 1" and "Issued Nov 25, 2026, 6:41 PM EST".
- **The list** starts with Dorchester 18.7%, Roxbury 14.2% and Mattapan 9.6%, all three flagged, then Hyde Park 9.58%, which is not flagged.
- **The legend** gives Flagged "9.6% or more", Near the threshold "4.8% to under 9.6%" and Low "under 4.8%".
- **Clicking Dorchester** opens a card with "18.7% chance of a surge" and "Flagged at 9.6% or more · Thursday, November 26, 2026".

Both ways were run on the branch `172-forecast-map` on 2026-12-03, in Chrome at desktop and phone width. The checks covered:
- the fixture date, both while it loads and once shown;
- a missing date and its button;
- a date that is not a date;
- the default date;
- the next-day arrow and the browser's Back button;
- hover and keyboard focus in both directions;
- a click that flies to a neighborhood, and the whole-city button;
- the phone list opened;
- reduced motion;
- the page with Leaflet blocked.

No script error occurred. Chrome's only console lines were its own notes on the 404 answers for dates the fixtures do not hold.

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
- **`tests/page.test.mjs`** checks the files the page ships:
  - the boundaries are the contract's 24 neighborhoods (the `unit` list in [`forecast-row.schema.json`](../docs/contracts/schemas/forecast-row.schema.json)), every ring is closed and inside Boston, and the file is small;
  - Leaflet is the only outside file, with integrity hashes;
  - the Open-Meteo attribution and the advisory note are on the page;
  - every local file the page loads exists;
  - no script writes HTML;
  - the level colors in `styles.css` are the map's;
  - the page asks the route that `Serving/src/serving/app.py` serves.

The command fails below 70 percent line coverage of the page's modules that the tests load. That is `forecast.mjs`, where every rule lives. `map.mjs` draws on the map and the DOM, which Node does not have, so the local run above is its check. Run on `172-forecast-map` on 2026-12-03, every test passed and `forecast.mjs` had 99.7 percent line coverage.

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

A merge to `main` that changes `Frontend/` deploys the page: the `Deploy` workflow ([`deploy.yml`](../.github/workflows/deploy.yml), ADR-042) rebuilds the serving image, which copies these files, and moves both services to it after a smoke test. That smoke test calls `/health` on `brt-web` but does not load the page, so run the page locally before merging. The service URLs and the commands that check a deploy are in the runbook's [Check a deploy](../docs/runbook/serving.md#check-a-deploy).

## Credits and licenses

- **Weather inputs:** Open-Meteo.com, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The page credits "Weather data by Open-Meteo.com" with the forecast provider, NOAA NCEP GFS (a U.S. government work), as `Data-Pipeline/scripts/open_meteo.py` and `docs/data/open-meteo.csv` do.
- **Neighborhood boundaries:** Boston Planning Department, Analyze Boston, PDDL (`Data-Pipeline/config/static_layers.csv`).
- **Map tiles:** © OpenStreetMap contributors, data under the ODbL, served under OpenStreetMap's tile usage policy.
- **Leaflet 1.9.4:** BSD 2-Clause.

## Limits

- **The agent brief is not on the page.** The brief contract names the map as a reader, but no route serves `forecasts/<date>.brief.json`.
- **Outside services.** The page needs unpkg for Leaflet and OpenStreetMap for the tiles. Without Leaflet it falls back to the list; without the tiles it shows the neighborhoods on a blank background.
- **A rerun replaces the forecast file** (forecast file contract, "Where it breaks"). The page reads the file again on each load, so a reload shows the new rows.
