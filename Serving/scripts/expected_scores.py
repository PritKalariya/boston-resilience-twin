#!/usr/bin/env python3
"""Score a /predict request with the saved model, the way the reload check scores it (#166, ADR-041).

Runs inside the model's own recorded training image, with no network, through `rollout.py expected`:

  python expected_scores.py --model model.joblib --request request.json --schema predict-request.schema.json \\
      --out expected.json

It loads model.joblib, builds one frame from the request rows with the dtypes the request schema gives each
input (an integer input is int64, every other input float64, a null is NaN), and writes `predict_proba`'s
column 1 for every row, unrounded. That is Model-Development/scripts/steps/step_reload_check.py's call
(`model.predict_proba(rows[inputs])[:, 1]`), made on the training image's own libraries, so what it writes is
what the model scores to, independent of the service's code. The service's answer is compared with it to 1e-9.

It imports nothing from the repository and reads no other file. It writes only --out.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def dtypes_of(schema: dict) -> dict[str, str]:
    """input name -> int64 or float64, from the request schema (predict.md, "The forecast rows file")."""
    properties = schema["$defs"]["row"]["properties"]
    return {name: ("int64" if properties[name]["type"] == "integer" else "float64")
            for name in schema["$defs"]["feature"]["enum"]}


def score(model, request: dict, dtypes: dict[str, str]) -> list[dict]:
    """[{unit, probability}] in the request's order. The model's own input names pick the columns."""
    import numpy as np
    import pandas as pd

    rows = request["rows"]
    features = [str(name) for name in model.feature_names_in_]
    missing = [name for name in features if name not in dtypes]
    if missing:
        raise SystemExit(f"the schema has no dtype for the model's inputs {missing}")
    frame = pd.DataFrame({name: pd.Series([row[name] for row in rows], dtype=dtypes[name]) for name in features},
                         columns=features)
    probability = np.asarray(model.predict_proba(frame), dtype="float64")[:, 1]
    return [{"unit": row["unit"], "probability": float(p)} for row, p in zip(rows, probability, strict=True)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True, help="model.joblib")
    parser.add_argument("--request", required=True, help="a predict/v1 request file")
    parser.add_argument("--schema", required=True, help="predict-request.schema.json")
    parser.add_argument("--out", required=True, help="where to write expected.json")
    args = parser.parse_args(argv)

    import joblib

    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    schema = json.loads(Path(args.schema).read_text(encoding="utf-8"))
    model = joblib.load(args.model)
    predictions = score(model, request, dtypes_of(schema))
    Path(args.out).write_text(json.dumps({"predictions": predictions}, indent=2) + "\n", encoding="utf-8")
    print(f"scored {len(predictions)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
