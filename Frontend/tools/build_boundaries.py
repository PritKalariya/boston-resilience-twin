"""Build the map page's neighborhood boundaries, Frontend/neighborhoods.geojson (#172).

The input is the static layer the data pipeline's ingest_static_layers stage writes,
Data-Pipeline/data/interim/static/neighborhoods_by_tract20.parquet: the 24 neighborhoods the model
forecasts (ADR-004), each made of whole 2020 census tracts, from the Boston Planning Department on
Analyze Boston (PDDL). Its names must equal the forecast contract's unit list
(docs/contracts/schemas/forecast-row.schema.json).

The 24 polygons are simplified together as one coverage (shapely.coverage_simplify), so two
neighbors keep one shared edge and no crack or overlap opens between them, then rounded to 5
decimals (about 1 m). TOLERANCE moves no point more than about 8 m, about 2 pixels at the page's
closest zoom. The output is a GeoJSON FeatureCollection with one feature per neighborhood, sorted
by name and one per line so a diff shows which ones changed, each with the single property `unit`,
the forecast rows' join key.

  python Frontend/tools/build_boundaries.py
  python Frontend/tools/build_boundaries.py --source <parquet> --out <geojson>

Python 3.12 with Data-Pipeline/requirements.txt (geopandas, shapely 2.2). The same input gives the
same bytes, so `git diff` after a rebuild shows whether anything changed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / "Data-Pipeline" / "data" / "interim" / "static" / "neighborhoods_by_tract20.parquet"
OUT = REPO / "Frontend" / "neighborhoods.geojson"
UNITS = REPO / "docs" / "contracts" / "schemas" / "forecast-row.schema.json"
NAME_COLUMN = "neighborhood"
TOLERANCE = 0.0001  # degrees, coverage_simplify's distance-like tolerance
DECIMALS = 5


def contract_units() -> list[str]:
    return sorted(json.loads(UNITS.read_text(encoding="utf-8"))["$defs"]["unit"]["enum"])


def holes(geometry) -> int:
    return sum(len(part.interiors) for part in getattr(geometry, "geoms", [geometry]))


def simplify(geometries: np.ndarray) -> np.ndarray:
    simplified = shapely.coverage_simplify(geometries, TOLERANCE, simplify_boundary=True)
    rounded = shapely.transform(simplified, lambda xy: np.round(xy, DECIMALS))
    return shapely.orient_polygons(rounded, exterior_cw=False)  # RFC 7946: exteriors counterclockwise


def problems(names: list[str], before: np.ndarray, after: np.ndarray) -> list[str]:
    """Why the simplified boundaries must not be written; empty when they may."""
    found = []
    if names != contract_units():
        found.append(f"the names are not the contract's 24 units: {names}")
    for name, geometry in zip(names, after, strict=True):
        if geometry.is_empty or geometry.geom_type not in ("Polygon", "MultiPolygon") or not geometry.is_valid:
            found.append(f"{name} is empty, not a polygon, or not valid after simplifying")
    if not shapely.coverage_is_valid(after, gap_width=0.0):
        found.append("two neighborhoods overlap or a shared edge no longer matches")
    if holes(shapely.union_all(after)) != holes(shapely.union_all(before)):
        found.append("a hole opened or closed inside the city")
    return found


def dumps(names: list[str], geometries: np.ndarray) -> str:
    features = [json.dumps({"type": "Feature", "properties": {"unit": name},
                            "geometry": shapely.geometry.mapping(geometry)}, separators=(",", ":"))
                for name, geometry in zip(names, geometries, strict=True)]
    return '{"type":"FeatureCollection","features":[\n' + ",\n".join(features) + "\n]}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", type=Path, default=SOURCE, help="the neighborhoods_by_tract20 parquet")
    parser.add_argument("--out", type=Path, default=OUT, help="the GeoJSON to write")
    args = parser.parse_args(argv)

    if not args.source.is_file():
        print(f"{args.source} is missing; Frontend/README.md, 'Rebuild the boundaries', says how to get it",
              file=sys.stderr)
        return 2
    layer = gpd.read_parquet(args.source)
    if layer.crs is None or layer.crs.to_epsg() != 4326:
        print(f"{args.source} is in {layer.crs}, not EPSG:4326", file=sys.stderr)
        return 1
    layer = layer.sort_values(NAME_COLUMN).reset_index(drop=True)
    names = layer[NAME_COLUMN].tolist()
    before = layer.geometry.to_numpy()
    after = simplify(before)
    found = problems(names, before, after)
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return 1
    text = dumps(names, after)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {args.out}: {len(names)} neighborhoods, "
          f"{int(shapely.get_num_coordinates(before).sum())} points down to "
          f"{int(shapely.get_num_coordinates(after).sum())}, {len(text.encode('utf-8'))} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
