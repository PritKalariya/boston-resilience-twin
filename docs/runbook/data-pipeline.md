# Runbook: Data pipeline steps

## Surge baseline re-check (ADR-005)

ADR-005 builds surge baselines from the same weeks of the previous 3 years,
both 311 systems combined. Rerun the check when any of these happens:

- the first new-system snow of 25 mm or more at Logan;
- a `docs/data/category-map.csv` PR that touches a storm group;
- the live quiet-day surge rate stays above the replay maximum for 30 days.

```bash
python Data-Pipeline/scripts/legacy_311.py
python Data-Pipeline/scripts/new_311.py
python Data-Pipeline/scripts/map_311.py --change-points Data-Pipeline/data/interim/change-points.csv
python Data-Pipeline/scripts/live_baselines.py --change-points Data-Pipeline/data/interim/change-points.csv
```

`map_311.py` writes the switch dates to the gitignored data folder here and
`live_baselines.py` reads them from there, so the committed
`docs/data/change-points.csv` only changes in a reviewed PR.
For snow, compare snow-day counts with the legacy range and look for
unmapped or non-snow categories that jump on snow days; open a category-map
PR if so, and update ADR-005.

## After-switch policy (ADR-021)

`map_311.py` flags legacy requests opened on or after their category's
first new-system day (`after_switch`). ADR-021 keeps them. The setting is
`after_switch_policy` in `Data-Pipeline/config/processing.csv`: `keep`
(default), `drop`, or `exclude_from_baselines` (counted on their day, left
out of baselines). Change it only in a reviewed PR that updates ADR-021,
regenerates counts and labels, and reports the change in totals.

Rerun the check after a new 311 export, after a category-map PR, and at the
first snow of the winter:

```bash
python Data-Pipeline/scripts/legacy_311.py
python Data-Pipeline/scripts/new_311.py
python Data-Pipeline/scripts/map_311.py --change-points Data-Pipeline/data/interim/change-points.csv
python Data-Pipeline/scripts/static_layers.py --download --manifest Data-Pipeline/data/interim/static-layers.csv
python Data-Pipeline/scripts/after_switch.py
```

The `--manifest` path keeps the committed `docs/data/static-layers.csv` as
it is. `after_switch.py` takes about 1.5 minutes and writes no files. Look
for a window where both systems logged many rows and the ratio under keep is
well above 1 (requests entered twice), and in winter for Snow Plowing rows
flagged `after_switch`.

## Weather and tide downloads

Four `daily_pipeline` tasks keep the raw weather and tide history (#7). They
are `ingest_*` tasks, so they retry twice on a network error; a missing key
fails at once, naming it.

| Task | Script | Source | Stored under `Data-Pipeline/data/raw/` | Key |
|---|---|---|---|---|
| `ingest_noaa_logan` | `noaa_logan.py` | NOAA CDO API v2, GHCN-D Logan (USW00014739), daily from 2015 | `weather/noaa_logan/<year>.json` | `NOAA_CDO_TOKEN` |
| `ingest_tides` | `tides.py` | CO-OPS Boston gauge 8443970, hourly observed and predicted from 2015, metres above MLLW, GMT | `tides/observed/` and `tides/predicted/`, `<year>-H1.json` and `-H2.json` | none |
| `ingest_nws_forecasts` | `nws.py forecasts` | NWS gridpoint data, office BOX at City Hall | `weather/nws_forecasts/<UTC date>/<updateTime>.json` | `NWS_USER_AGENT` |
| `ingest_nws_alerts` | `nws.py alerts` | NWS active alerts, zone MAZ015 and county MAC025 | `weather/nws_alerts/<UTC date>/<updated>.json` | `NWS_USER_AGENT` |

Files are stored exactly as the source returned them (NOAA's pages are joined
into one file per year, values unchanged). Reruns are safe:

- **History (NOAA, tides).** A `_manifest.json` records each file's period,
  download time and SHA-256. It lives in `Data-Pipeline/data/state/`
  (`state/weather/noaa_logan/`, `state/tides/observed/` and `/predicted/`),
  not in `raw/`: it changes every run, so a run with nothing new leaves `raw/`
  byte for byte as it was and DVC records no new version. A period is final once it was downloaded
  long enough after it ended for the source to stop revising it: NOAA 30 days,
  tide observations 45 days (verified data lags about a month), predictions at
  once. A final file is never fetched again; any other is fetched whole and
  replaces its file only after its checks pass, so a failed run keeps the old
  file. CO-OPS takes at most 365 days per request, hence the half-years.
- **Snapshots (NWS).** NWS keeps no archive, so each run saves what is current,
  named by NWS's own issue time. A rerun with nothing new writes nothing.

Run one task, or a script directly from the repo root:

```bash
docker compose exec airflow-scheduler airflow tasks test daily_pipeline ingest_tides
python Data-Pipeline/scripts/tides.py
python Data-Pipeline/scripts/noaa_logan.py     # needs NOAA_CDO_TOKEN
python Data-Pipeline/scripts/nws.py forecasts  # needs NWS_USER_AGENT
```

The first tide run fetches 48 half-years (about 30 s); after that a run
fetches only the current half-years.

Logan reports no snow depth (`SNWD`) from 2015 on, although the station has
it in older years, so those files hold seven of the eight elements. Peak gust
(`WSF5`) misses 8 days in 2015 to 2023, the gap ADR-003 counts.

- **`<task> cannot start: NOAA_CDO_TOKEN not set` (or `NWS_USER_AGENT`).** The
  key is empty in the container. Fill `.env` ([API keys in .env](local-stack.md#api-keys-in-env)), then
  `docker compose up -d --wait`.
- **NOAA `HTTP 400 ... Token parameter is required` or `not valid`.** The
  token is missing or wrong; check it with docs/data-access.md.
- **NOAA `HTTP 429` or `HTTP 503`.** CDO's rate limit or an outage; the task
  retries, and allows 10,000 requests a day per token.
- **NWS `HTTP 403`.** The user agent is empty or not accepted.
- **`... has no data for a ... long over`.** A finished period came back empty,
  which a source should never do; the run stops instead of storing nothing.
  Check the source's status page and rerun later.
- **`_manifest.json is not valid JSON`.** Fix it, or delete it (under
  `Data-Pipeline/data/state/`): the source is then fetched again from 2015,
  replacing files only where they changed.

## Static layers

`Data-Pipeline/config/static_layers.csv` lists each static layer: file name, source URL, publisher, vintage, license, and the key column that must be present, unique and non-blank. To add or replace a layer, change a row there in a reviewed PR.

```bash
python Data-Pipeline/scripts/static_layers.py --download   # fresh clone: fetch missing files, then load
python Data-Pipeline/scripts/static_layers.py              # files already in Data-Pipeline/data/raw/static/
python Data-Pipeline/scripts/static_layers.py --refresh    # fetch every file again (source updated)
```

Raw files go to `Data-Pipeline/data/raw/static/` and the loaded layers to `Data-Pipeline/data/interim/static/` (vectors as GeoParquet in EPSG:4326), both gitignored. The run rewrites `docs/data/static-layers.csv` with the source CRS, row count, retrieval date and SHA-256 of each file; commit it with the change. A changed hash after `--refresh` means the city published a new version, so check the row counts before using it. The run stops on a missing, empty or unreadable file, a missing or duplicate key, or a layer that falls outside Boston after reprojection (usually a wrong CRS).

## Weather download (Open-Meteo, issue #8)

`Data-Pipeline/scripts/open_meteo.py` downloads hourly Open-Meteo weather at Boston Logan for each set in `Data-Pipeline/config/open_meteo.csv`. What each set is, and which one validation and test may use: the table in [docs/data/README.md](../data/README.md#open-meteo-weather). To change a model, start date, value or the place, change the config in a reviewed PR. Set c (day-before forecasts) starts 2024-01-21, GFS's first full day of day-before values, and has no rain or snowfall before early December 2024 (README table).

```bash
python Data-Pipeline/scripts/open_meteo.py --dry-run                              # what a run would download; writes nothing
python Data-Pipeline/scripts/open_meteo.py                                        # download what is missing or newly finished
python Data-Pipeline/scripts/open_meteo.py --only first_hours_ecmwf_ifs --force   # download one set again, every year
```

What a run does, for each set:
1. Finds the last day to store, counted from the run's as-of date (`--as-of`, a Boston date; default today in Boston), never from the clock (#160). `end = yesterday`: the day before the as-of date. `end = latest_values` (ERA5, about 5 days behind): one small request finds the last full day with values. `end = tomorrow` (the day-before GFS set): as-of + 2 through 23:00 UTC, the UTC day in which tomorrow's Boston day ends, so the evening run has every hour of tomorrow. Those newest hours are still forecasts when stored, so a `tomorrow` year whose last day is as-of - 1 or later is downloaded again on every run; once the day is over the stored hours are the archived values.
2. Splits the dates into calendar years. A year already stored through that day is skipped without a request. For `end = yesterday`, a year counts as stored only once its last day has every hour of every value that has data. A last day with gaps, for example a 31 December downloaded before Open-Meteo had its evening hours, is never taken as complete. It is fetched again on every run for 7 days after that day, then once a week until the gaps are filled. Until then its manifest entry has `final_day_complete: false`, the values with gaps (`final_day_gaps`) and the date of the last check (`final_day_checked`), `docs/data/open-meteo.csv` shows the missing hours, and a run that skips it prints `last day still has gaps in [...], next check on or after <date>`. A check that brings nothing new rewrites no year file. A value with no data at all (showers in ECMWF IFS before 2025) stays missing and is not a gap.
3. Downloads each other year whole and checks the answer: not empty, valid JSON, no Open-Meteo error, in UTC, every hour and value present, numbers only, grid point within 0.5 degrees of Logan. Only then does it replace the year file, and only if its bytes changed. A failed check keeps the stored file, logs the year as `failed`, and the run exits with code 1.
4. Updates the set's `_manifest.json` (download time, start date, last hour stored, grid point, hours with data per value, whether the last day is complete) and adds a line to `_runs.jsonl`, both under `Data-Pipeline/data/state/open_meteo/<set>/`.
5. After a run with no failure, writes `docs/data/open-meteo.csv` with the attribution, coverage, download time and SHA-256 of every file, and only if its content changed. With `--only`, the other sets keep their rows as they are, and so does a set with no files on this machine. A run with a failure leaves the file alone. Commit it with the change; a DAG run should write it under `Data-Pipeline/data/` with `--attribution`, and the `ingest_open_meteo` task does: `Data-Pipeline/data/state/open_meteo/open-meteo.csv` (docs/data is read-only in the containers).

Output: `Data-Pipeline/data/raw/open_meteo/<set>/<year>.json` (the downloads, nothing else) and `Data-Pipeline/data/state/open_meteo/<set>/` (`_manifest.json`, `_runs.jsonl`), gitignored and local only. A rerun with nothing new rewrites no year file and no attribution row. An evening run (`--evening`) also stores the `tomorrow` set's answer under `<set>/evening/` in the state folder, for the parity check ([Evening forecast inputs (#160, ADR-039)](evening-inputs.md#evening-forecast-inputs-160-adr-039)). Nothing is uploaded; raw data reaches Cloud Storage only through DVC (#18, #19). No API key is needed.

Rate limits: the free API allows 600 calls a minute and 10,000 a day, and a request counts as one call per 2 weeks of data for up to 10 values. A year of one set is about 26 calls, about 31 for set c, which asks for 12 values. The first full downloads were 13 requests for sets a and b (about 300 calls) and 3 requests for set c (about 85 calls), 5 seconds apart (`--pause`). A daily rerun sends 1 to 4 requests: the ERA5 check and the latest year of each set that has new days, plus one for each year whose incomplete last day is due for a check (step 2). HTTP 429 stops the run at once: the remaining years and sets are listed as not tried and nothing more is requested. A temporary server error (HTTP 5xx) is tried again after 10 and 30 seconds.

Run it after about 01:00 UTC, when the model run that covers yesterday's last hours has been published (4 to 6 hours after it starts). An earlier run is still valid, and the next day's run replaces that year whole.

Moving files from the old layout (once). Before the #8 review, each set's `_manifest.json` and `_runs.jsonl` sat in its raw folder. Move them from the repo root before the next run; the year files stay where they are and nothing is downloaded again:
```
mkdir -p Data-Pipeline/data/state/open_meteo/history_era5 Data-Pipeline/data/state/open_meteo/first_hours_ecmwf_ifs Data-Pipeline/data/state/open_meteo/day_before_ncep_gfs_global
mv -n Data-Pipeline/data/raw/open_meteo/history_era5/_manifest.json Data-Pipeline/data/raw/open_meteo/history_era5/_runs.jsonl Data-Pipeline/data/state/open_meteo/history_era5/
mv -n Data-Pipeline/data/raw/open_meteo/first_hours_ecmwf_ifs/_manifest.json Data-Pipeline/data/raw/open_meteo/first_hours_ecmwf_ifs/_runs.jsonl Data-Pipeline/data/state/open_meteo/first_hours_ecmwf_ifs/
mv -n Data-Pipeline/data/raw/open_meteo/day_before_ncep_gfs_global/_manifest.json Data-Pipeline/data/raw/open_meteo/day_before_ncep_gfs_global/_runs.jsonl Data-Pipeline/data/state/open_meteo/day_before_ncep_gfs_global/
ls -a Data-Pipeline/data/raw/open_meteo/*
```
`mv -n` never overwrites; `ls -a` should show only year files. Until the move, the script reads the old manifests in place, never changes them, and logs a warning. If a run already wrote a manifest under `state/`, the old one in the raw folder is out of date: delete it, and keep the old log as `_runs_before_move.jsonl` next to the new one.

When something goes wrong:
- A year shows `failed`: the reason is in the output and in `_runs.jsonl` under `Data-Pipeline/data/state/open_meteo/<set>/`. The stored file is unchanged; fix the cause and rerun.
- `its files were downloaded with other settings`: the config's model, place or values changed under an existing set name. Give the set a new name (a new folder), or rerun with `--force` to replace its files.
- `start moved from <old> to <new>`: the config's start date moved later under an existing set name. Give the set a new name, or rerun with `--force`, which drops the stored years before the new start (manifest entries and year files) and downloads the rest again. An earlier start just downloads the new years.
- `_manifest.json is not valid JSON`, or `entry '<year>.json' lacks ...` (or another entry problem): the manifest under `Data-Pipeline/data/state/open_meteo/<set>/` is broken. Fix the entry, or delete the entry or the whole manifest; the next run downloads those years again.
- `no full day with values in the 14 days up to ...`: ERA5 is late or the API is down. Try again later.
- HTTP 429: the run stopped at once. Wait an hour and rerun; finished years are not downloaded again.
- `docs/data/open-meteo.csv not written`: the run had a failure (fix it and rerun), or the file lost its attribution columns (restore it from git).

## Spatial join (311 requests to tracts and neighborhoods)

`spatial_join.py` places every request in `311_combined.parquet` by its coordinates, in a 2020 tract and the ADR-004 neighborhood that holds it, and writes `Data-Pipeline/data/interim/311_located.parquet`. It needs the static layers loaded first.

```bash
python Data-Pipeline/scripts/spatial_join.py
```

The run adds `geoid20`, `unit` (the neighborhood a request is counted in) and `location`, and prints the share with no unit by year and system. `location` is `placed` or the reason there is no unit: `no_coordinates` (missing or not a number), `placeholder` (a default point listed in `Data-Pipeline/config/placeholder_locations.csv`, matched within about a metre), `outside_boston` (no 2020 tract) or `no_neighborhood` (tract 9815.02, which the city leaves out of every neighborhood). A latitude and longitude entered the wrong way round are swapped back and counted. If a new default point turns up (one spot holding thousands of requests with no neighborhood), add it to the placeholder file in a reviewed PR.

## Daily counts

`daily_counts.py` turns `311_located.parquet` into the table labels are built from (ADR-004): one row per unit, day and storm group, every day present and zero-filled, in `Data-Pipeline/data/processed/daily_counts.parquet`.

```bash
python Data-Pipeline/scripts/daily_counts.py                                     # 2015-01-01 to the last full day of both systems
python Data-Pipeline/scripts/daily_counts.py --start 2025-01-01 --end 2025-12-31 # one year
```

`requests` counts every request kept under `after_switch_policy` (ADR-021); `baseline_requests` counts the ones baselines may use, which under `keep` is the same number. The run prints each step from the combined table to the counted total (unmapped, not storm-related, after_switch, each no-location reason, no date, outside the range) and stops if the counts do not add up to the total.

## Surge labels and features (#16)

Three scripts, each a `daily_pipeline` task (`ingest_alert_history`, `surge_labels`, `feature_table`):

```bash
python Data-Pipeline/scripts/alert_history.py --download   # NWS alert history (ADR-014 A+): pull every year not yet final, then prepare
python Data-Pipeline/scripts/surge_labels.py --grid        # labels under the chosen rule, plus the surge rate of every rule
python Data-Pipeline/scripts/feature_table.py              # features per unit and day, without weather and tides
python Data-Pipeline/scripts/feature_table.py --noaa-dir Data-Pipeline/data/raw/weather/noaa_logan \
  --forecast-dir Data-Pipeline/data/raw/open_meteo/day_before_ncep_gfs_global \
  --tides-dir Data-Pipeline/data/raw/tides/predicted       # with weather and tides, as the feature_table task runs it
```

**Alert history.** `alert_history.py` pulls the Iowa Environmental Mesonet bulk VTEC download for NWS office BOX one year at a time into `Data-Pipeline/data/raw/nws_alerts/box_<year>.csv`, as published. IEM files an alert under the year it starts, so from 15 December the next year is pulled too. A year is final once it was pulled at least 14 days after it ended, because alerts that start late in December are still cancelled or upgraded in January; until then every `--download` pulls it again, and `--refresh` pulls every year. `_downloads.json` in `Data-Pipeline/data/state/nws_alerts/` (`--state-dir`) records when each year was pulled, so `raw/nws_alerts/` holds the IEM files and nothing else, as with #7 and #8; a pull that brings the same bytes leaves the stored file as it was. The first `--download` after the A+ change pulls every year once. A pull without IEM's columns (an error page) never replaces a stored year. `--download` also fetches the first bulletin of each Boston alert from IEM's text service into `Data-Pipeline/data/raw/nws_alerts/bulletins/<product_id>.txt` (#107), one request at a time with a 0.5 s pause: about 20 minutes on a first run (1,134 bulletins of 2015 to 2026 on 2026-11-11, #107), then only new ones, since a stored bulletin never changes. An answer without a VTEC string (an error page) is never stored. Without `--download`, a missing bulletin stops the run and names the file. It writes `Data-Pipeline/data/interim/nws_alerts.parquet`: one row per area and first bulletin for zone MAZ015 and county MAC025, with the first bulletin (`utc_prodissue`), the first-announced begin (`first_begin_utc`, from the alert's VTEC string in that bulletin's segment for Boston), the first-announced end (`utc_init_expire`) and `ended_early_utc`, the time IEM records a cancellation or upgrade (status CAN or UPG with `utc_expire` equal to `utc_updated`). The other last-state fields are dropped, so no feature can use them (ADR-014, Option A+). The run prints alerts per year and area, to compare with ADR-014, how many alerts ended early, a warning for any CAN or UPG row that fails the check, and any alert type missing from `docs/data/alert-map.csv`; add a row for it in a reviewed PR.

**Evening freshness check.** In the evening run, after 18:00 and after #7's `ingest_nws_alerts` has saved a snapshot, `alert_history.py --download --check-nws Data-Pipeline/data/raw/weather/nws_alerts --settings Data-Pipeline/config/labels_features.csv` stops with `FreshnessError` before writing when the IEM pull or the newest snapshot is older than the cutoff, or when a Boston alert message the NWS sent before 18:00 (or its cancellation or upgrade) is not in the pull yet. The task retries on its own; if it keeps failing, check https://mesonet.agron.iastate.edu and clear the task later. Never build the features without the check: a missing alert would count as zero. It logs how many minutes IEM's newest update is older than the pull, the most IEM can have lagged. In `daily_pipeline` only an evening run passes `--check-nws` (ADR-039); each stop message and its fix is in [When an evening run fails](evening-inputs.md#when-an-evening-run-fails).

**Labels.** `surge_labels.py` compares each storm group's requests with its ADR-005 baseline (built from `baseline_requests`) under the rule marked `chosen` in `Data-Pipeline/config/surge_rules.csv`. A cell is a surge when any group in `label_groups` (`Data-Pipeline/config/labels_features.csv`) surges (ADR-004). With fewer than 20 history days there is no label: `surge` is blank, not false, so labels start on 2016-01-06. ADR-027 froze the rule (`sd_k2_m5`) and the label groups (`snow_ice;tree`, flooding out), so changing either takes a new ADR first, then a reviewed PR that marks another row `chosen` or edits `label_groups`.

**Features.** `feature_table.py` writes `Data-Pipeline/data/processed/features.parquet`, one row per unit and day: 311 lags up to day D minus `feature_min_lag_days`; NWS alerts first sent before `forecast_cutoff_local` (18:00 Boston time) the evening before D that as first announced begin before D ends and end after D begins (#107), and that were not cancelled or upgraded before that cutoff, one count per alert even when it covers both zone and county; calendar fields; static attributes from `Data-Pipeline/data/interim/static/`. With `--noaa-dir` and `--forecast-dir` it adds weather: Logan's observed values of day D up to 2023-12-31, and after that the GFS day-before forecasts known at the cutoff (ADR-003), with `wx_source` saying which. With `--tides-dir` it adds the highest predicted water level of the Boston day. Missing weather and tide values stay blank, and the run prints how many forecast days are missing. If this year's NOAA or GFS file or this half-year's tide file is not stored yet, its days stay blank and the task log has a warning naming the file and the features left blank; a missing earlier file stops the task. It stops if a row uses a later 311 day, a 311 feature differs from the counts read by date, a cutoff is not before D, a row after 2023 has observed weather of its own day or a forecast available only after the cutoff, or a day has no weather or tide row at all. `Data-Pipeline/config/feature_catalog.csv` lists every column and whether the model may use it. The `feature_table` task passes the three folders the ingest tasks fill and stops before it runs, naming the folder, if one is missing (for example when `ingest_noaa_logan` has never run because `NOAA_CDO_TOKEN` is not set). A GFS value counts as available 7 hours after its run started (`forecast_issue_margin_hours`), so day D takes 1-day values only from runs up to 12 UTC on D-1 and 2-day values for its later hours; the evidence is in `docs/feature-table.md`.

**Slices.** A label needs the 3 years before its day and a feature the 28 days before, so in a slice both tasks read the full build's `Data-Pipeline/data/processed/daily_counts.parquet` and write only the slice's days. Run the full build once before a slice. If its counts end before the slice does, both tasks stop before writing and name the missing days (`daily counts cover ... have no counts`); run the full build again, then the slice.

## Schema and statistics (every run)

`schema_stats.py` describes the processed tables on every run (#35): for each table, the schema (columns, types, share missing) and summary statistics (numeric spread, category shares, rows per year). In `daily_counts`, where every unit and group has the same number of rows, the category shares are shares of requests, so a storm group's share of the counts is tracked.

```bash
python Data-Pipeline/scripts/schema_stats.py            # located and daily_counts, into Data-Pipeline/data/processed/stats/
python Data-Pipeline/scripts/schema_stats.py --no-docs  # skip the Great Expectations data docs
```

Outputs in `Data-Pipeline/data/processed/stats/` (versioned with the rest of `Data-Pipeline/data/` by DVC):

- `<table>.json`: the schema and statistics. Replaced each run, so the previous run's numbers are the version before it.
- `drift.json`: shifts from the previous run beyond the thresholds in `Data-Pipeline/config/stats_thresholds.csv`, plus every schema change (a column added, removed or retyped).
- `data_docs/index.html`: Great Expectations data docs showing the same numbers. Open it in a browser.

The run compares with the previous run's files before replacing them, and builds the data docs before it writes any JSON, so a failed run leaves the previous files as they were. If the statistics, the thresholds and the data docs are all unchanged it writes nothing, so a rerun on the same data leaves the folder as it was. `drift.json` keeps the statistics it compared against (`baselines`), so after a threshold change a rerun on the same data checks that same comparison again with the new values. Shifts are printed and saved but do not fail the run; the validation steps (#17) are what stop a run. To change a threshold, edit the config in a reviewed PR. A table that does not exist yet (`daily_counts` before #15 merges) is skipped and reported.

## 311 ingestion (issue #6)

Code: `Data-Pipeline/scripts/ingest_311.py`. Schedule: `Data-Pipeline/config/ingest_311_sources.csv`. In Airflow it is two tasks of `daily_pipeline` ([Run the data pipeline DAG](local-stack.md#run-the-data-pipeline-dag)): `ingest_legacy_311` runs the script with `--system legacy`, then `ingest_new_311` with `--system new_system`. They run one after the other because both write the same schedule state.

### What a run does
For each source, in order:
1. Not due: skip, no request.
2. Due: read the Analyze Boston catalog entry. If change detection is `catalog` and the hash, size, and last-modified time are unchanged, skip.
3. Otherwise download to a temporary file, check it (not empty, the columns its parser reads, at least one record), and only then replace the current file. A download identical to the current file leaves the file untouched. A failed check keeps the current file, logs the source as `failed`, and leaves it due for the next run.

| Files | Every | Change detection |
|---|---|---|
| 2015.csv to 2024.csv | 30 days | catalog |
| 2025.csv | 7 days | catalog |
| 2026.csv | 1 day | catalog |
| new_system.csv | 1 day | none (catalog size is stale), always downloaded when due |

The script writes these local folders only (all gitignored) and never uploads anything; raw data reaches Cloud Storage only through DVC (see Versioning to Cloud Storage below).
- `Data-Pipeline/data/raw/311/`: the downloads only, byte for byte: `<year>.csv` and `new_system.csv`. `legacy_311.py` and `new_311.py` read these. A run with nothing new leaves the folder exactly as it was.
- `Data-Pipeline/data/state/311/_manifest.json`: schedule state, catalog fingerprints, sha256, row counts. A manifest written before the direct upload was removed may still hold an `uploaded` section; it is ignored.
- `Data-Pipeline/data/state/311/_runs.jsonl`: one line per run: every file's action (`downloaded`, `updated`, `skipped`, `failed`), reason, rows, previous rows, malformed rows.
- `Data-Pipeline/data/interim/new_system_as_published.parquet`: new-system records as text, timestamps untouched (they end in `+00` but are Boston local time; see ADR-020), plus `source_system = new`, the label `map_311.py` uses. Written when `new_system.csv` changed or the parquet is missing or is not the one last written. In the DAG it goes to the run's folder, so a slice writes its own.

The first run downloads everything: about 1.7 GB of legacy files plus about 25 MB for the new system.

### Run by hand
From the repo root:
```
python Data-Pipeline/scripts/ingest_311.py --dry-run
python Data-Pipeline/scripts/ingest_311.py
python Data-Pipeline/scripts/ingest_311.py --system legacy
python Data-Pipeline/scripts/ingest_311.py --only legacy_2024 --force
```
`--dry-run` asks the catalog about the due sources and writes nothing. `--system` limits a run to one system, as the DAG tasks do. `--force` ignores the schedule for the selected sources. Exit code 1 means at least one file failed; the current files were kept.

### Move files from the old layout (once)
Before the #6 review the script kept its state and the parquet inside `raw/311/`. If your `Data-Pipeline/data/raw/311/` has `_manifest.json`, `_runs.jsonl` or a `prepared/` folder, run these from the repo root before the first run of this version:
```
mkdir -p Data-Pipeline/data/state/311
mv -n Data-Pipeline/data/raw/311/_manifest.json Data-Pipeline/data/state/311/
mv -n Data-Pipeline/data/raw/311/_runs.jsonl Data-Pipeline/data/state/311/
rm Data-Pipeline/data/raw/311/prepared/new_system.parquet
rmdir Data-Pipeline/data/raw/311/prepared
ls -a Data-Pipeline/data/raw/311 Data-Pipeline/data/state/311
```
- The downloads stay where they are, and the moved manifest keeps their schedule, so nothing is downloaded again.
- `mv -n` never overwrites a file that is already there. `rmdir` removes only an empty folder.
- The old `prepared/new_system.parquet` is derived data with the old label (`new_system`). The next run writes `Data-Pipeline/data/interim/new_system_as_published.parquet` from `new_system.csv`, with `new`.
- `ls -a` should show only the CSV files in `raw/311/`, and `_manifest.json` and `_runs.jsonl` in `state/311/`.
- Until you move them, the script reads the old `raw/311/_manifest.json` without changing it and logs a warning, so a run still downloads only what is due. That run writes `state/311/_manifest.json`, so `mv -n` then leaves the old files in place: delete the old `raw/311/_manifest.json` (it is out of date) and keep the old log next to the new one with `mv -n Data-Pipeline/data/raw/311/_runs.jsonl Data-Pipeline/data/state/311/_runs_before_move.jsonl`.

### Versioning to Cloud Storage
There is no direct upload: issue #6 requires raw data to reach GCS only through DVC. Each file in `raw/311/` is a persist out of the `ingest_legacy_311` or `ingest_new_311` stage in `Data-Pipeline/dvc.yaml` (#18), so it is versioned and pushed with the rest of the data ([Versioned data (DVC)](dvc.md#versioned-data-dvc)). `raw/311/` holds only the downloads and changes only when a source changed, so DVC sees a new version only then.

`gs://boston-resilience-twin-data/raw/311/` still holds 1,739,455,041 bytes from an earlier direct upload by this script, outside DVC. The team decides whether to keep or delete them; do not delete them before that.

### Airflow environment
The tasks run like every `daily_pipeline` task: `docker-compose.yaml` mounts `Data-Pipeline/data` writable at `/opt/airflow/repo/Data-Pipeline/data`, so a task writes the same folders as a run by hand, and `pipeline_steps.py` passes every path. Like every `ingest_*` task they retry twice (about 5 to 10, then 10 to 15 minutes). A failed source makes the script exit with code 1, which fails the task; a missing `ingest_311_sources.csv` fails at once without retrying. `max_active_runs` is 1 and the two tasks run one after the other, so two runs never write the same files. Unlike other steps, the 311 ingest tasks do not delete their outputs before they run (`keep_outputs` in `pipeline_steps.py`): their outputs are the downloads.

### When something goes wrong
- A source shows `failed`: read its `reason` in the task log or `Data-Pipeline/data/state/311/_runs.jsonl`. The old file is still in place. Fix the cause, then clear the task or wait for the next run.
- `_manifest.json is not valid JSON`: fix it by hand, or delete it. Deleting makes the next run download every file again; files whose content did not change are kept as they are.
- The log says `no schedule state in ... yet; reading .../raw/311/_manifest.json`: the state is still in the old place. See Move files from the old layout.
- 403 `SignatureDoesNotMatch` from S3: the redirect handler in `ingest_311.py` strips the `:443` that Analyze Boston writes into its S3 links. If this comes back, check that `CkanClient` still uses `StripDefaultPortRedirect`.

### Each January
Add a row for the new year (for example `legacy_2027`) with its resource id from `https://data.boston.gov/api/3/action/package_show?id=311-service-requests`, `refresh_days` 1. Change the previous year to 7 and the one before it to 30. Change it by PR, like any config.
