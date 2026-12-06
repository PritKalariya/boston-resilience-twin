"""Reading D5's contract files (#159, docs/contracts/) from a local copy of the bucket.

The JSON Schemas are the validator, so there is no second copy of a contract in code. The image holds the
schemas at /app/contracts/schemas; a checkout has them at docs/contracts/schemas. MONITORING_SCHEMAS
overrides both.

The metric descriptors (docs/contracts/fixtures/metrics/metric-names.json) and the two config files the
monitor reads as committed (Data-Pipeline/config/feature_catalog.csv, Model-Development/config/
poverty_groups.csv) are found the same way: in the image under /app, in a checkout at their repo paths.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

SCHEMA_FILES = {
    "decision": "retrain-decision.schema.json",
    "manifest": "data-manifest.schema.json",
    "monitoring": "monitoring-output.schema.json",
}

# Where each contract file sits in the bucket, relative to its root (docs/contracts/*.md, "Location").
DECISIONS_DIR = Path("monitoring/decisions")
LATEST_DECISION = DECISIONS_DIR / "latest.json"
LATEST_MANIFEST = Path("manifests/latest.json")
MANIFESTS_DIR = Path("manifests")
FORECASTS_DIR = Path("forecasts")
MONITORING_DIR = Path("monitoring")
BUCKET_URI = "gs://boston-resilience-twin-data"

# Each file the image copies to /app (Monitoring/Dockerfile), with its path in a checkout.
REPO_FILES = {
    "metric-names.json": ("/app/contracts/metric-names.json", "docs/contracts/fixtures/metrics/metric-names.json"),
    "feature_catalog.csv": ("/app/config/feature_catalog.csv", "Data-Pipeline/config/feature_catalog.csv"),
    "poverty_groups.csv": ("/app/config/poverty_groups.csv", "Model-Development/config/poverty_groups.csv"),
}


class ContractError(ValueError):
    """A contract file that exists but is not valid JSON or does not match its schema."""


def schemas_dir() -> Path:
    override = os.environ.get("MONITORING_SCHEMAS", "").strip()
    if override:
        return Path(override)
    here = Path(__file__).resolve()
    candidates = [Path("/app/contracts/schemas")] + [p / "docs" / "contracts" / "schemas" for p in here.parents]
    for candidate in candidates:
        if (candidate / SCHEMA_FILES["decision"]).is_file():
            return candidate
    raise FileNotFoundError("no contract schemas found: set MONITORING_SCHEMAS to docs/contracts/schemas")


def repo_file(name: str) -> Path:
    """One of REPO_FILES: the image's copy, else the checkout's file."""
    in_image, in_repo = REPO_FILES[name]
    candidates = [Path(in_image)] + [p / in_repo for p in Path(__file__).resolve().parents]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"{name} is neither at {in_image} nor at {in_repo} in a checkout")


def local_path(bucket: Path, uri: str) -> Path:
    """Where a gs://boston-resilience-twin-data/... object sits in the local copy of the bucket."""
    prefix = BUCKET_URI + "/"
    if not uri.startswith(prefix) or ".." in uri.split("/"):
        raise ContractError(f"{uri!r} is not an object of {BUCKET_URI}")
    return Path(bucket) / uri.removeprefix(prefix)


def validator(kind: str) -> Draft202012Validator:
    schema = json.loads((schemas_dir() / SCHEMA_FILES[kind]).read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def read(path: Path, kind: str) -> dict | None:
    """The file's JSON, checked against its schema; None when the file does not exist."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContractError(f"{path}: not readable JSON ({exc})") from exc
    errors = sorted(validator(kind).iter_errors(data), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        where = "/".join(str(part) for part in first.absolute_path) or "(top level)"
        raise ContractError(f"{path}: does not match {SCHEMA_FILES[kind]} at {where}: {first.message}")
    return data
