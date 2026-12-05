"""Settings: the brief's rules from Agents/config, and where the service runs from the environment.

Agents/config/brief.csv holds every rule the brief follows (the Gemini model, the decimals, the association
rule, the cause words), so a change to one is a reviewed pull request. Agents/config/feature_labels.csv lists
the inputs an association may name, with their kind and a plain label for the prompt. A label holds no digit:
the prompt shows Gemini no number it could copy into the text (ADR-044, decision 5).

The environment says where the service runs:

  GEMINI_PROJECT    the project whose Vertex AI the Gemini calls go to (project 2); required
  AGENT_CONFIG_DIR  the folder of brief.csv and feature_labels.csv (default /app/config)
  SCHEMAS_DIR       the contract schemas (default /app/contracts/schemas)

A missing or bad setting stops the process at startup with one line.
"""

from __future__ import annotations

import csv
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

KINDS = ("ratio", "count", "amount", "gust")
THINKING_LEVELS = ("LOW", "MEDIUM", "HIGH")
WINDOWS = ("7d", "30d")
DECIMALS = ("probability", "threshold", "ratio", "amount", "gust", "count", "health")
PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
LOCATION = re.compile(r"[a-z]+(?:-[a-z]+[0-9]+)?")
BUCKET = re.compile(r"[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]")
MODEL = re.compile(r"[a-z0-9][a-z0-9.-]*")


class ConfigError(ValueError):
    """The settings cannot start the service; the message is one line."""


@dataclass(frozen=True)
class Label:
    feature: str
    kind: str
    label: str


@dataclass(frozen=True)
class Settings:
    data_bucket: str
    gemini_project: str
    gemini_model: str
    gemini_location: str
    gemini_thinking_level: str
    gemini_max_output_tokens: int
    gemini_timeout_seconds: float
    gemini_retry_wait_seconds: float
    max_calls_per_request: int
    monitoring_window: str
    decimals: Mapping[str, int]
    ratios_per_unit: int
    wind_advisory_gust_mph: float
    max_text_chars: int
    cause_words: tuple[str, ...]
    labels: tuple[Label, ...]
    schema_path: Path

    def features(self, kind: str) -> tuple[str, ...]:
        """The inputs of one kind, in the order feature_labels.csv lists them."""
        return tuple(label.feature for label in self.labels if label.kind == kind)

    def label(self, feature: str) -> Label:
        for label in self.labels:
            if label.feature == feature:
                return label
        raise KeyError(feature)


def read_table(path: Path, columns: tuple[str, ...]) -> list[dict[str, str]]:
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            if tuple(reader.fieldnames or ()) != columns:
                raise ConfigError(f"{path.name} has columns {reader.fieldnames}, not {list(columns)}")
            return list(reader)
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror or exc}") from None


def _number(rows: Mapping[str, str], name: str, kind: type, minimum: float, maximum: float | None = None,
            above: bool = False):
    text = rows[name]
    try:
        value = kind(text)
    except ValueError:
        raise ConfigError(f"brief.csv {name} is {text!r}, not {'a whole number' if kind is int else 'a number'}") from None
    if (value <= minimum if above else value < minimum) or (maximum is not None and value > maximum):
        bound = f"above {minimum}" if above else f"at least {minimum}"
        limit = f" and at most {maximum}" if maximum is not None else ""
        raise ConfigError(f"brief.csv {name} is {text}; it must be {bound}{limit}")
    return value


def _matching(rows: Mapping[str, str], name: str, pattern: re.Pattern) -> str:
    if not pattern.fullmatch(rows[name]):
        raise ConfigError(f"brief.csv {name} is {rows[name]!r}, which is not a valid value")
    return rows[name]


def _choice(rows: Mapping[str, str], name: str, options: tuple[str, ...]) -> str:
    if rows[name] not in options:
        raise ConfigError(f"brief.csv {name} is {rows[name]!r}; it must be one of {', '.join(options)}")
    return rows[name]


def read_labels(path: Path) -> tuple[Label, ...]:
    labels, seen = [], set()
    for row in read_table(path, ("feature", "kind", "label")):
        feature, kind, label = row["feature"].strip(), row["kind"].strip(), row["label"].strip()
        if not feature or feature in seen:
            raise ConfigError(f"feature_labels.csv names {feature!r} twice or not at all")
        if kind not in KINDS:
            raise ConfigError(f"feature_labels.csv gives {feature} the kind {kind!r}; it must be one of {', '.join(KINDS)}")
        if not label or re.search(r"\d", label):
            raise ConfigError(f"feature_labels.csv's label for {feature} is empty or has a digit: {label!r}")
        seen.add(feature)
        labels.append(Label(feature, kind, label))
    if not labels:
        raise ConfigError("feature_labels.csv lists no input")
    return tuple(labels)


def load(config_dir: Path, gemini_project: str, schemas_dir: Path) -> Settings:
    rows = {row["setting"]: row["value"].strip() for row in read_table(config_dir / "brief.csv",
                                                                         ("setting", "value", "options", "note"))}
    expected = {"data_bucket", "gemini_model", "gemini_location", "gemini_thinking_level", "gemini_max_output_tokens",
                "gemini_timeout_seconds", "gemini_retry_wait_seconds", "max_calls_per_request", "monitoring_window",
                "ratios_per_unit", "wind_advisory_gust_mph", "max_text_chars", "cause_words",
                *(f"decimals_{name}" for name in DECIMALS)}
    if set(rows) != expected:
        missing, extra = sorted(expected - set(rows)), sorted(set(rows) - expected)
        raise ConfigError(f"brief.csv is missing {missing} and has unknown settings {extra}")
    if not PROJECT.fullmatch(gemini_project or ""):
        raise ConfigError(f"GEMINI_PROJECT is {gemini_project!r}; set it to the project 2 id")
    cause_words = tuple(word.strip().lower() for word in rows["cause_words"].split(";") if word.strip())
    if not cause_words:
        raise ConfigError("brief.csv cause_words is empty")
    schema_path = schemas_dir / "agent-brief.schema.json"
    if not schema_path.is_file():
        raise ConfigError(f"{schema_path} does not exist; SCHEMAS_DIR must hold the contract schemas")
    return Settings(
        data_bucket=_matching(rows, "data_bucket", BUCKET),
        gemini_project=gemini_project,
        gemini_model=_matching(rows, "gemini_model", MODEL),
        gemini_location=_matching(rows, "gemini_location", LOCATION),
        gemini_thinking_level=_choice(rows, "gemini_thinking_level", THINKING_LEVELS),
        gemini_max_output_tokens=_number(rows, "gemini_max_output_tokens", int, 1),
        gemini_timeout_seconds=_number(rows, "gemini_timeout_seconds", float, 0, above=True),
        gemini_retry_wait_seconds=_number(rows, "gemini_retry_wait_seconds", float, 0),
        max_calls_per_request=_number(rows, "max_calls_per_request", int, 1),
        monitoring_window=_choice(rows, "monitoring_window", WINDOWS),
        decimals={name: _number(rows, f"decimals_{name}", int, 0, 6) for name in DECIMALS},
        ratios_per_unit=_number(rows, "ratios_per_unit", int, 0),
        wind_advisory_gust_mph=_number(rows, "wind_advisory_gust_mph", float, 0, above=True),
        max_text_chars=_number(rows, "max_text_chars", int, 1),
        cause_words=cause_words,
        labels=read_labels(config_dir / "feature_labels.csv"),
        schema_path=schema_path,
    )


def from_env(env: Mapping[str, str] | None = None) -> Settings:
    """Settings from env (default: the process environment). Raises ConfigError on a bad setting."""
    env = os.environ if env is None else env
    return load(Path(env.get("AGENT_CONFIG_DIR", "/app/config")), env.get("GEMINI_PROJECT", ""),
                Path(env.get("SCHEMAS_DIR", "/app/contracts/schemas")))
