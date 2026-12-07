# History file

## Purpose

Boston's storm-related 311 requests day by day, beside their usual level and the neighborhoods in surge, for the map page's History tab. The evening run rebuilds it from that evening's final labels, so the history grows by a day each evening and nobody copies data by hand. It holds counts only: no forecast and no model output.

## Location

`gs://boston-resilience-twin-data/forecasts/history.json`, project 1: one file, replaced each evening. It sits under `forecasts/`, the one prefix the web service may read (ADR-038 decision 4), and it holds only counts of public 311 requests (ADR-037), so nothing non-public lands there.

## Producer

#239: the evening run's `write_history` task (`daily_pipeline`, #162), right after `write_manifest`, from the labels file that manifest names.

## Consumers

#239: `brt-web`'s `GET /history`, which returns the file unchanged, and the map page's History tab (#172).

## Fields

| name | type | unit or format | null | meaning |
|---|---|---|---|---|
| `contract` | string | `history/v1` | no | |
| `as_of` | string | `YYYY-MM-DD`, Boston | no | the evening run that wrote the file |
| `data_version` | string | `sha256:` + 64 hex | no | that evening's live manifest, whose labels the file counts |
| `rule_id` | string | | no | the surge rule of those labels, their `rule_id` (`sd_k2_m5`, ADR-027) |
| `first` | string | `YYYY-MM-DD`, Boston | no | the first day in `days`: the first day on which every neighborhood has a label |
| `last` | string | `YYYY-MM-DD`, Boston | no | the last day in `days`: the manifest's `last_final_label_date` |
| `columns` | array | `["date", "requests", "usual", "surge_units"]` | no | the names of the four places in each day |
| `days` | array | | no | one entry a day from `first` to `last`, oldest first |
| `days[][0]` | string | `YYYY-MM-DD`, Boston | no | the date |
| `days[][1]` | integer | requests | no | the city's snow and ice plus tree requests that day, all 24 neighborhoods together |
| `days[][2]` | number | requests, one decimal | no | their usual level: the labels' `mean_snow_ice` plus `mean_tree`, added over the 24 neighborhoods |
| `days[][3]` | integer | 0 to 24 | no | the neighborhoods in surge that day |
| `years` | array of integers | | no | every calendar year from `first`'s to `last`'s |
| `surge_days` | array | | no | one entry per neighborhood, all 24, sorted by name |
| `surge_days[].unit` | string | neighborhood | no | |
| `surge_days[].by_year` | array of integers | days | no | the neighborhood's surge days in each year of `years`, in the same order |

## Rules

- `days` has one entry a day, with no gaps, oldest first. `first` and `last` are its first and last dates.
- `last` is the manifest's `last_final_label_date`, so it is at least 2 days before `as_of`. Newer days are not final yet and wait for a later evening.
- `years` runs from `first`'s year to `last`'s with no gaps. The first and last years are partial.
- `surge_days` lists the 24 neighborhoods once each, sorted by name, and each `by_year` has one count for each year of `years`.
- For each year, the neighborhoods' surge days add up to the sum of `surge_units` over that year's days.
- `usual` is rounded to one decimal. `requests` and every count are whole numbers.
- A neighborhood is in surge on a day when its label's `surge` is true: its snow and ice or its tree requests surged (`sd_k2_m5`; flooding is not part of the label, ADR-027). The file adds the labels up; it never applies a rule itself.
- `data_version` is that evening's manifest's, the same value its forecast file carries.
- An older evening, rerun later, never replaces a file whose `as_of` is newer.

## Example

[fixtures/forecasts/history.json](fixtures/forecasts/history.json): seven synthetic days, 2026-11-16 to 2026-11-22, written on the evening of the 2026-11-25 manifest fixture, with ten surge days across seven neighborhoods.

## Schema

[schemas/history-file.schema.json](schemas/history-file.schema.json)

## Versioning

`history/v1`. A new field or a changed column is breaking (no extra fields in v1). A new surge rule changes the numbers, not the format: `rule_id` names the rule, and the whole history changes at once, because the labels are rebuilt from the start.

## Where it breaks

- **The evening run fails before `write_history`.** The file stays as the last evening left it, and `as_of` says how old it is.
- **No evening has written it yet.** `GET /history` answers 404, and the page says the history appears after the evening run.
- **A rebuilt history.** A new category mapping or surge rule changes every day at once. `data_version` and `rule_id` tell a reader which labels the numbers came from.
- **Size.** About 30 bytes a day, so it grows by about 11 KB a year.
- **Days that are not final.** The last two or three days before `as_of` can still change with late 311 reports, so they appear on a later evening.
