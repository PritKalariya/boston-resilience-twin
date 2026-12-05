"""Everything in a brief but its text, built from the input files (#173, docs/contracts/agent-brief.md).

flagged       the forecast's rows with prediction 1, most probable first and then by unit.
associations  the inputs that go with each flag, by a fixed rule (ADR-044, decision 3). Per flagged
              neighborhood, from its row of the forecast rows file:
              - its highest 311 request ratios to its own usual level (ratios_per_unit of them), each only
                when it shows above 1.0, since a ratio shown as 1.0 says "usual" and goes with nothing;
              - every National Weather Service alert count of 1 or more;
              - forecast precipitation and snowfall that show above 0.0;
              - the forecast strongest gust, when it reaches the Wind Advisory gust criterion.
              An input with no value for the unit and day is never named (the contract).
model_health  f1 and recall of the monitoring window, and fairness.gap, copied from the newest monitoring
              file; {"value": null, "reason": "no data"} for all three before the first exists.
claims        one per number the text shows: the threshold, each flagged probability, each association, and
              each health metric with a value. value is the source's own value, never rounded; display is
              f"{value:.{d}f}" with d from brief.csv, the critic's rule.
facts         what Gemini is given: one per distinct number, with the key the text writes it as ({f1}).
              Weather and alerts are the same for every neighborhood, so rain forecast in three flagged
              neighborhoods is three claims and one fact: the text states it once (ADR-044, decision 5).
units         every neighborhood in the forecast, flagged or not: the names the text is checked against.
key_of        each claim's id to its fact's key, so a critic failure that names a claim (c3) reaches
              Gemini as the key it wrote ({f3}); Gemini never sees claim ids.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

from agents.config import Settings
from agents.inputs import BadInput, Inputs, is_number

CONTRACT = "brief/v1"
# Meters per second in one mile per hour, exactly (the international mile is 1609.344 m).
MPS_PER_MPH = 0.44704
REASONS = ("insufficient data", "no data", "undefined")
WINDOW_WORDS = {"7d": "seven", "30d": "thirty"}
REASON_WORDS = {
    "no data": "no forecast has been graded yet",
    "insufficient data": "too few graded surges so far",
    "undefined": "it is not defined for the forecasts graded so far",
}
# The labels of the two facts every forecast has; prompt.py's example uses them too.
THRESHOLD_LABEL = "the model's threshold: a neighborhood whose surge probability is at or above it is flagged"
PROBABILITY_LABEL = "the probability of a surge in storm-related service requests tomorrow"


@dataclass(frozen=True)
class Fact:
    key: str
    display: str
    label: str


@dataclass(frozen=True)
class Draft:
    forecast_date: str
    model_version: str
    data_version: str
    flagged: list[dict]
    model_health: dict
    claims: list[dict]
    facts: tuple[Fact, ...]
    unmeasured: tuple[str, ...]  # the health metrics without a value, in words
    units: tuple[str, ...]  # every neighborhood in the forecast, flagged or not
    key_of: dict[str, str]  # claim id to the key of its fact

    def document(self, text: str) -> dict:
        """The brief with this text, its fields in the contract's order."""
        return {
            "contract": CONTRACT,
            "forecast_date": self.forecast_date,
            "model_version": self.model_version,
            "data_version": self.data_version,
            "flagged": copy.deepcopy(self.flagged),
            "model_health": copy.deepcopy(self.model_health),
            "text": text,
            "claims": copy.deepcopy(self.claims),
        }


def display(value: int | float, decimals: int) -> str:
    return f"{value:.{decimals}f}"


def associations(row: dict, settings: Settings) -> list[tuple[str, int | float, str]]:
    """(feature, value, kind) of the inputs the rule names for one neighborhood's row, in the rule's order."""
    decimals = settings.decimals

    def value(feature: str):
        found = row.get(feature)
        return found if is_number(found) else None

    ratio_order = settings.features("ratio")
    ratios = [(value(f), f) for f in ratio_order
              if value(f) is not None and float(display(value(f), decimals["ratio"])) > 1.0]
    ratios.sort(key=lambda pair: (-pair[0], ratio_order.index(pair[1])))
    picked = [(feature, found, "ratio") for found, feature in ratios[:settings.ratios_per_unit]]
    picked += [(f, value(f), "count") for f in settings.features("count") if value(f) is not None and value(f) >= 1]
    picked += [(f, value(f), "amount") for f in settings.features("amount")
               if value(f) is not None and float(display(value(f), decimals["amount"])) > 0.0]
    cut = settings.wind_advisory_gust_mph * MPS_PER_MPH
    picked += [(f, value(f), "gust") for f in settings.features("gust") if value(f) is not None and value(f) >= cut]
    return picked


def _metric(document: dict, path: tuple[str, ...], uri: str) -> dict:
    found = document
    for part in path:
        found = found.get(part) if isinstance(found, dict) else None
    if not isinstance(found, dict) or set(found) != {"value", "reason"}:
        raise BadInput(f"{uri} has no metric object at {'.'.join(path)}")
    value, reason = found["value"], found["reason"]
    if value is None and reason in REASONS:
        return {"value": None, "reason": reason}
    if is_number(value) and 0 <= value <= 1 and reason is None:
        return {"value": value, "reason": None}
    raise BadInput(f"{uri} has {found!r} at {'.'.join(path)}, not a value from 0 to 1 or a null with a reason")


def build(inputs: Inputs, settings: Settings) -> Draft:
    forecast, decimals = inputs.forecast, settings.decimals
    day = forecast.forecast_date.isoformat()
    flagged_rows = forecast.flagged()
    claims: list[dict] = []
    groups: dict[tuple, dict] = {}  # one per fact, in the order the claims first name it
    group_of: dict[str, tuple] = {}  # claim id to its fact's group

    def claim(value, decimals_of: str, file: str, field: str, row: dict | None, label: str, unit: str | None = None):
        shown = display(value, decimals[decimals_of])
        claim_id = f"c{len(claims) + 1}"
        claims.append({"id": claim_id, "value": value, "display": shown,
                       "source": {"file": file, "field": field, "row": row}})
        group_of[claim_id] = (file, field, value, shown)
        group = groups.setdefault(group_of[claim_id], {"display": shown, "label": label, "units": []})
        if unit is not None:
            group["units"].append(unit)

    first_unit = flagged_rows[0]["unit"] if flagged_rows else min(row["unit"] for row in forecast.rows)
    claim(forecast.threshold, "threshold", forecast.uri, "threshold", {"unit": first_unit, "date": day},
          THRESHOLD_LABEL)

    flagged = []
    for row in flagged_rows:
        unit = row["unit"]
        claim(row["probability"], "probability", forecast.uri, "probability", {"unit": unit, "date": day},
              PROBABILITY_LABEL, unit)
        named = associations(inputs.rows[unit], settings)
        for feature, value, kind in named:
            claim(value, kind, inputs.rows_uri, feature, {"unit": unit, "date": day}, settings.label(feature).label, unit)
        flagged.append({"unit": unit, "probability": row["probability"],
                        "associations": [{"feature": feature, "value": value} for feature, value, _ in named]})

    unmeasured = []
    if inputs.monitoring is None:
        model_health = {name: {"value": None, "reason": "no data"} for name in ("f1", "recall", "fairness_gap")}
    else:
        window = settings.monitoring_window
        days = WINDOW_WORDS[window]
        paths = {
            "f1": (("windows", window, "f1"), f"the model's F-score on the forecasts graded over the latest {days} "
                                              "days, from zero to one"),
            "recall": (("windows", window, "recall"), "the share of actual surges the model flagged over the latest "
                                                      f"{days} days (recall), from zero to one"),
            "fairness_gap": (("fairness", "gap"), "the gap in recall between the higher-poverty and the lower-poverty "
                                                  "neighborhoods over the latest thirty days, from zero to one"),
        }
        model_health = {}
        for name, (path, label) in paths.items():
            metric = _metric(inputs.monitoring.document, path, inputs.monitoring.uri)
            model_health[name] = metric
            if metric["value"] is None:
                unmeasured.append(f"{label}: not measured yet, as {REASON_WORDS[metric['reason']]}")
            else:
                claim(metric["value"], "health", inputs.monitoring.uri, ".".join(path) + ".value", None, label)
    if inputs.monitoring is None:
        unmeasured.append(f"model health (F-score, recall and fairness gap): not measured yet, as "
                          f"{REASON_WORDS['no data']}")

    facts, key_of_group = [], {}
    for number, (group_key, group) in enumerate(groups.items(), start=1):
        key_of_group[group_key] = f"f{number}"
        units = group["units"]
        named = f"{', '.join(units[:-1])} and {units[-1]}" if len(units) > 1 else (units[0] if units else "")
        facts.append(Fact(key=f"f{number}", display=group["display"],
                          label=f"{named}: {group['label']}" if named else group["label"]))
    return Draft(forecast_date=day, model_version=forecast.model_version, data_version=forecast.data_version,
                 flagged=flagged, model_health=model_health, claims=claims, facts=tuple(facts),
                 unmeasured=tuple(unmeasured), units=tuple(sorted(row["unit"] for row in forecast.rows)),
                 key_of={claim_id: key_of_group[group] for claim_id, group in group_of.items()})
