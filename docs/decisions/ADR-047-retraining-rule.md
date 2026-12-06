# ADR-047: The retraining rule: three reasons read from the monitoring output, thresholds frozen from a replay of the champion on the test window

- Status: proposed
- Date: 2026-12-05
- Owner: Srikarmk
- Phase: deploy
- Amends ADR-007: the drift-threshold rule is the trigger for good (ADR-037 cut the learned controller), its thresholds are calibrated on a replay of the test window, not of 2016 to 2024, and the rule reads the monitoring output (ADR-045) rather than computing its own metrics. Only ADR-007's status line changes, to point here.

## Context

#170 (D16) replaces the decide stub of the monitor workflow (#163) with the rule that writes `monitoring/decisions/<date>.json` ([retrain-decision.md](../contracts/retrain-decision.md)). ADR-007 decided that a drift-threshold rule triggers retraining and set no values; ADR-037 cut the learned controller and said the rule's thresholds are calibrated on a replay. The issue fixes the shape: 30-day F1 below the champion's validation F1 minus a margin, drift lasting several days, and a recall gap above 0.15 between the poverty groups, calibrated so the rule fires a few times a season, not daily, with at most one triggered retrain a day.

What the replay found, before any threshold was set (run below, champion registry version 1, manifest `2026-12-04`):
- **The 30-day F1 is 0 most of the off-season.** From April to December a 30-day window holds 5 to 19 surge neighborhood-days, and the champion flags few of them. With the issue's floor of 5 positives, an F1 rule fires on most days of the year.
- **Drift is high almost every day.** The relative-volume inputs (`tree_rel*`, `snow_ice_rel*`) differ from the 2024 reference on most days, so the median drift share is about 0.26. A drift line below 0.30 fires most days whatever the run length.
- The recall gap needs 5 positives a group, which only storm months have, so it is null most of the year and rarely fires.

## Decision

1. **The rule reads the monitoring output and nothing else.** Each reason is a test on `monitoring/<date>.json` (ADR-045's metrics, computed once by #169): `f1_decay` on `windows.30d`, `drift_persistent` on `drift.share` of today and the days before it, `fairness_gap` on `fairness.gap` and the groups' positives. A null metric gives no reason. The F1 floor is the served model's `validation.f1` from its registry `metadata.json`, which the workflow already downloads, so it follows each promotion without a file change.
2. **The thresholds** (`Retraining-Controller/config/thresholds.yaml`), chosen from the replay:
   - `f1_decay`: margin 0.10, at least 20 positives in the window. The floor is 0.2435 for version 1.
   - `drift_persistent`: share 0.30 or more on each of 5 monitoring dates in a row.
   - `fairness_gap`: above 0.15 (the project spec), at least 5 positives in each group.
   - cooldown: 14 days.
3. **The cooldown is the decision's `cooldown_until`**, today plus 14 days on a retrain, which the dispatch rule (#163) already reads. The rule never looks at earlier decisions; one dispatch a date, none while a `model.yml` run is in progress and the forced path stay the dispatch rule's.
4. **The decide step runs in the Monitoring image**, which copies `src/retraining` and the thresholds file, so the workflow builds one image. `Retraining-Controller/` has its own image and CI job for the replay and the tests; the replay reuses `monitoring.grade` and `monitoring.drift`, so the replay's metrics are the live ones.
5. **The alert policies' drift line is 0.35** (`alerts.drift_share`), above the rule's 0.30, because the alert fires on one day over its line.
6. **The replay writes no decision files.** Its decisions are rows of `timeline.csv` (`source` would be `replay`), so nothing it makes can reach `monitoring/decisions/`.

## Alternatives considered

| Option | Retrains in the replay (18 months) | Failure behavior |
|---|---|---|
| **20 F1 positives, drift 0.30 for 5 days, 5 a group, 14-day cooldown (chosen)** | 14 (`summary.json` `dispatched`) | Two summer F1 retrains (June 2026) on windows of 20 to 22 positives |
| 30 F1 positives, drift 0.30 for 7 days, 10 a group, 14-day cooldown | 9 | The F1 reason never fires; drift does most of the work |
| 20 F1 positives, drift 0.25 for 7 days, 5 a group, 7-day cooldown | 42 | Retrains about weekly through winter and spring |
| The issue's floor of 5 F1 positives | over 25 on F1 alone | Fires all summer on windows whose F1 is 0 |
| Calibrate on replays of 2016 to 2024 (ADR-007) | not run | Training years carry observed weather and the model was fitted on them: every metric is an upper bound, and the champion's own threshold was chosen on 2024 |

## Consequences

- Calibrating on the test window means the replay is not an unbiased estimate of how often the rule fires live; it is the window nothing was fitted on, which the issue chose.
- After a promotion the F1 floor moves with the new version's validation F1; the alert policy's copy (#171) must be re-applied by hand.
- The F1 alert means something only with 20 positives in the window; without that condition it fires most of the summer.
- The rule fires on drift most often. If live drift stays above 0.30 through a season, the rule retrains every 14 days, which the cooldown caps.

## Revisit when

- During the live run the rule fires on most days, or never (ADR-007's own trigger).
- #169 changes how drift is measured or which reference years it uses.
- A retrained model changes the off-season F1 enough that the 20-positive minimum no longer separates storm windows from quiet ones.

## Evidence

- The replay: `Retraining-Controller/replay/` (`summary.json`, `timeline.csv`, `replay.png`), champion `model.joblib` sha256 `80cb778e55b6fdef5fd94f3a0a44ab6fcb21e2079482e6d34d440da28a77b740` (registry version 1, byte-identical to the `ci-lightgbm` model of `model.yml` run 47440889548), manifest `2026-12-04`, 2025-01-01 to 2026-06-30.
