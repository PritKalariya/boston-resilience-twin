"""What the grade and drift steps need beyond the manifests and forecast files (#169).

Reads the local copy of the bucket after the workflow has downloaded every manifest and forecast file, and
writes `inputs.json` for the runner to fetch:
- `files`: each DVC file as {uri, path} (path relative to the local bucket, where the steps look for it):
  the latest manifest's labels and features, and the forecast rows of the evening before each of the last
  14 forecast dates, from that evening's manifest;
- `model_version` and `model_run_id`: the newest forecast's, the model Serving/scripts/deploy.py --dry-run
  --version fetches for the drift reference. Null with no forecast yet.

With no manifest or no forecast yet, both are empty and the steps after it skip. Exit codes: 0, or 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

from monitoring import data
from monitoring.contracts import LATEST_MANIFEST, ContractError, local_path, read
from monitoring.drift import current_dates


def plan(bucket: Path) -> dict:
    bucket = Path(bucket)
    manifest = read(bucket / LATEST_MANIFEST, "manifest")
    forecasts = data.forecast_paths(bucket)
    if manifest is None or not forecasts:
        why = "no manifest in the bucket yet" if manifest is None else "no forecast file in the bucket yet"
        return {"files": [], "model_version": None, "model_run_id": None, "why": why}

    wanted = [manifest["files"]["labels"], manifest["files"]["features"]]
    for day in current_dates(max(forecasts)):
        evening = data.manifest_of(bucket, day - timedelta(days=1))
        if evening is not None:
            wanted.append(evening["files"]["forecast_rows"])
    files, seen = [], set()
    for entry in wanted:
        uri = entry["content_path"]
        if uri not in seen:
            seen.add(uri)
            files.append({"uri": uri, "path": local_path(Path("."), uri).as_posix()})
    newest = data.read_forecast(forecasts[max(forecasts)])
    return {"files": files, "model_version": str(newest["model_version"].iloc[0]),
            "model_run_id": str(newest["model_run_id"].iloc[0]), "why": f"newest forecast {max(forecasts)}"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List the DVC files and the model the monitor needs (#169).")
    parser.add_argument("--bucket", required=True, help="local copy of the data bucket's layout")
    parser.add_argument("--out", required=True, help="the inputs.json to write")
    args = parser.parse_args(argv)
    try:
        content = plan(Path(args.bucket))
        Path(args.out).write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError, KeyError, ContractError) as exc:
        print(f"inputs failed: {exc}", file=sys.stderr)
        return 2
    print(f"inputs: {len(content['files'])} files, model version {content['model_version']} ({content['why']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
