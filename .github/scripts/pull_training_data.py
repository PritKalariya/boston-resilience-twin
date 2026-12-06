"""Pull the two files training reads, from a data manifest or from the git dvc.lock (#167, ADR-046).

Runs on the model workflow's runner, never in the training image, after the Google auth step (the
credentials file it exports is the one gcsfs and DVC pick up):

    python .github/scripts/pull_training_data.py --source dvc_lock [--manifest gs://.../<as_of>.json] --main-run true \
        --out artifacts/manifest.json

Where the data comes from:
- `--manifest URI`, a dispatch's manifest (monitor.yml sends one with a retrain): that manifest, whatever the
  source. A dated file's as_of must be its file name's date. On main (--main-run true, where the registry is
  written) it is refused while the source is dvc_lock: before go-live a manifest is tried on a branch.
- `--source manifest` (model.yml's DATA_SOURCE after go-live): manifests/latest.json, checked byte for byte
  against the dated file of its as_of. A missing latest.json fails; there is no fallback.
- `--source dvc_lock` (DATA_SOURCE until go-live, and the reference backtest, ADR-043): `dvc pull` of the
  two files the git dvc.lock names.

From a manifest, labels and features are downloaded by their content_path, which must be the md5's object
in the DVC remote of .dvc/config. Both go to .partial files first; only when both have the manifest's md5
and size do they replace the files training reads, so a failure while downloading or checking leaves the
old pair as it was. The replace is two renames: a failure between them, or in writing --out, exits 2 and can
leave new labels beside old features, which the next pull replaces. The manifest's exact bytes go to --out: their sha256 is the run's data version, and the steps get it as
--manifest. A manifest whose feature_catalog_sha256 is not the checkout's catalog gets a warning: training
reads the checkout's catalog and stops on an input the features lack. From the dvc.lock nothing is written
to --out.

Exit codes: 0 pulled, 2 the data cannot be pulled (a message names why). Every failure is exit 2, a bucket
or network error too, never 1, which the model workflow reads as a failed gate (ADR-028).
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import re
import subprocess
import sys
import traceback
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFESTS = "gs://boston-resilience-twin-data/manifests"  # docs/contracts/data-manifest.md, Location
CONTRACT = "manifest/v1"
SOURCES = ("manifest", "dvc_lock")
# What training reads (training.csv labels and features), keyed by the manifest's files entries.
FILES = {"labels": Path("Data-Pipeline/data/processed/labels.parquet"),
         "features": Path("Data-Pipeline/data/processed/features.parquet")}
CATALOG = Path("Data-Pipeline/config/feature_catalog.csv")
MANIFEST_URI = re.compile(re.escape(MANIFESTS) + r"/(\d{4}-\d{2}-\d{2}|latest)\.json")
MD5 = re.compile(r"[0-9a-f]{32}")
CHUNK = 1 << 20
REQUESTS_TIMEOUT_S = 60  # per request; gcsfs waits forever by default


class PullError(Exception):
    """The data cannot be pulled; the message names why."""


class Bucket:
    """The data bucket through gcsfs (pinned in requirements-pull.txt). read returns None for a missing
    object, a missing bucket included, since gcsfs maps every 404 to FileNotFoundError."""

    def __init__(self):
        import gcsfs

        self.fs = gcsfs.GCSFileSystem(requests_timeout=REQUESTS_TIMEOUT_S)

    def read(self, uri: str) -> bytes | None:
        try:
            with self.fs.open(uri, "rb") as handle:
                return handle.read()
        except FileNotFoundError:
            return None

    def open(self, uri: str):
        return self.fs.open(uri, "rb")


def _read(bucket, uri: str) -> bytes | None:
    """bucket.read, with any error but a missing object turned into a PullError naming the URI."""
    try:
        return bucket.read(uri)
    except Exception as exc:  # a 403 is an OSError; aiohttp and HTTP errors are neither
        raise PullError(f"cannot read {uri}: {type(exc).__name__}: {exc}") from exc


def dvc_remote(root: Path = ROOT) -> str:
    """The url of the default DVC remote in .dvc/config."""
    config = configparser.ConfigParser()
    config.read(root / ".dvc" / "config", encoding="utf-8")
    name = config.get("core", "remote", fallback="")
    url = config.get(f"'remote \"{name}\"'", "url", fallback="")
    if not url.startswith("gs://"):
        raise PullError(f".dvc/config names no gs:// url for its default remote {name!r}")
    return url.rstrip("/")


def check_manifest(raw: bytes, remote: str) -> dict:
    """The manifest's as_of, catalog sha256 and labels and features entries, after the checks a download
    relies on."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise PullError(f"the manifest is not JSON: {exc}") from None
    if not isinstance(data, dict) or data.get("contract") != CONTRACT:
        raise PullError(f"the manifest is not a {CONTRACT} data manifest")
    try:
        date.fromisoformat(str(data.get("as_of")))
    except ValueError:
        raise PullError(f"the manifest's as_of is not a date: {data.get('as_of')!r}") from None
    entries = {}
    for name in FILES:
        entry = (data.get("files") or {}).get(name)
        if not isinstance(entry, dict):
            raise PullError(f"the manifest of {data['as_of']} has no files.{name}")
        md5, size = entry.get("md5"), entry.get("size_bytes")
        if not isinstance(md5, str) or not MD5.fullmatch(md5):
            raise PullError(f"files.{name}.md5 is not 32 lowercase hex: {md5!r}")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise PullError(f"files.{name}.size_bytes is not a positive integer: {size!r}")
        expected = f"{remote}/files/md5/{md5[:2]}/{md5[2:]}"
        if entry.get("content_path") != expected:
            raise PullError(f"files.{name}.content_path {entry.get('content_path')!r} is not the DVC remote's "
                            f"object for its md5, {expected}")
        entries[name] = {"md5": md5, "size_bytes": size, "content_path": expected}
    return {"as_of": data["as_of"], "feature_catalog_sha256": data.get("feature_catalog_sha256"), "files": entries}


def _as_of(raw: bytes, uri: str) -> str:
    try:
        return str(json.loads(raw.decode("utf-8")).get("as_of"))
    except (ValueError, AttributeError):
        raise PullError(f"{uri} is not a JSON object") from None


def find_manifest(bucket, uri: str | None) -> tuple[str, bytes]:
    """(the dated URI, the manifest's bytes): the given URI, or latest.json checked against its dated file.
    A dated file must hold the as_of its name says."""
    uri = uri or f"{MANIFESTS}/latest.json"
    name = MANIFEST_URI.fullmatch(uri)
    if not name:
        raise PullError(f"--manifest must be {MANIFESTS}/<YYYY-MM-DD>.json or latest.json, got {uri!r}")
    raw = _read(bucket, uri)
    if raw is None:
        raise PullError(f"{uri} does not exist (or the bucket cannot be found)")
    as_of = _as_of(raw, uri)
    if name.group(1) != "latest":
        if as_of != name.group(1):
            raise PullError(f"{uri} holds the manifest of as_of {as_of!r}, not of its file name's date")
        return uri, raw
    dated = f"{MANIFESTS}/{as_of}.json"
    if not MANIFEST_URI.fullmatch(dated) or _read(bucket, dated) != raw:
        raise PullError(f"{uri} is not byte-identical to {dated}, so the data version would be ambiguous")
    return dated, raw


def download(bucket, name: str, entry: dict, partial: Path) -> None:
    """The file at entry's content_path into partial, checked against the manifest's md5 and size.
    The partial file is removed on any failure."""
    partial.parent.mkdir(parents=True, exist_ok=True)
    digest, size = hashlib.md5(), 0
    try:
        with bucket.open(entry["content_path"]) as source, open(partial, "wb") as sink:
            while chunk := source.read(CHUNK):
                digest.update(chunk)
                size += len(chunk)
                sink.write(chunk)
        if digest.hexdigest() != entry["md5"] or size != entry["size_bytes"]:
            raise PullError(f"{name}: the downloaded file has md5 {digest.hexdigest()} and {size} bytes, but "
                            f"the manifest lists md5 {entry['md5']} and {entry['size_bytes']} bytes")
    except BaseException as exc:
        partial.unlink(missing_ok=True)
        if isinstance(exc, PullError):
            raise
        if isinstance(exc, FileNotFoundError):
            raise PullError(f"{name}: {entry['content_path']} does not exist in the DVC remote") from None
        if isinstance(exc, Exception):
            raise PullError(f"{name}: cannot download {entry['content_path']}: "
                            f"{type(exc).__name__}: {exc}") from exc
        raise


def catalog_sha256(root: Path) -> str:
    """The checkout's feature catalog as the manifest hashes it: its bytes with LF line endings."""
    return hashlib.sha256((root / CATALOG).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def pull_dvc_lock(root: Path, run=subprocess.run) -> None:
    """The two files the git dvc.lock names, by `dvc pull` of those two only (never a bare pull)."""
    paths = [str(path) for path in FILES.values()]
    if run(["dvc", "pull", *paths], cwd=root).returncode != 0:
        raise PullError("dvc pull of the labels and features failed")


def pull(source: str, uri: str | None, out: Path, root: Path = ROOT, bucket=None, run=subprocess.run) -> list[str]:
    """Pull the training files; returns the lines to print, the first saying where they came from."""
    if source not in SOURCES:
        raise PullError(f"--source must be one of {list(SOURCES)}, got {source!r}")
    out.unlink(missing_ok=True)
    if not uri and source == "dvc_lock":
        pull_dvc_lock(root, run)
        lines = ["data: the git dvc.lock (DATA_SOURCE dvc_lock)"]
    else:
        bucket = bucket or Bucket()
        dated, raw = find_manifest(bucket, uri)
        manifest = check_manifest(raw, dvc_remote(root))
        partials = {name: (root / FILES[name]).with_name(FILES[name].name + ".partial") for name in FILES}
        try:
            for name, entry in manifest["files"].items():
                download(bucket, name, entry, partials[name])
            for name, partial in partials.items():
                partial.replace(root / FILES[name])
        finally:
            for partial in partials.values():
                partial.unlink(missing_ok=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        lines = [f"data: the manifest {dated}, data version sha256:{hashlib.sha256(raw).hexdigest()}"]
        if manifest["feature_catalog_sha256"] != catalog_sha256(root):
            lines.append(f"warning: the manifest of {manifest['as_of']} was built with feature catalog "
                         f"{str(manifest['feature_catalog_sha256'])[:12]}, not this checkout's {catalog_sha256(root)[:12]}: "
                         "training reads this checkout's catalog and stops on an input the features lack")
    for path in FILES.values():
        if not (root / path).is_file() or (root / path).stat().st_size == 0:
            raise PullError(f"{path} is missing or empty after the pull")
    return lines


def refuse_before_go_live(source: str, uri: str | None, main_run: bool) -> None:
    """A manifest dispatched on main while DATA_SOURCE is dvc_lock is refused: a retrain there would train on
    live data and write the registry before go-live confirmed the first manifest (ADR-046 decision 2)."""
    if uri and main_run and source == "dvc_lock":
        raise PullError(f"a manifest dispatched on main ({uri}) needs DATA_SOURCE manifest: before go-live, try it "
                        "with a branch dispatch (docs/runbook/model-ci.md, Go-live)")


def report(lines: list[str], summary: str | None) -> None:
    """Print the lines, a warning as a workflow command, and add them to the job summary as plain sentences:
    workflow commands work on stdout only."""
    for line in lines:
        print(f"::warning::{line.removeprefix('warning: ')}" if line.startswith("warning: ") else line)
    if summary:
        items = [f"Warning: {line.removeprefix('warning: ')}" if line.startswith("warning: ")
                 else line.removeprefix("data: ") for line in lines]
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("### Training data\n" + "".join(f"- {item}\n" for item in items))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", required=True, choices=SOURCES, help="model.yml's DATA_SOURCE")
    parser.add_argument("--manifest", default="", help="a dispatch's manifest URI; it wins over --source")
    parser.add_argument("--main-run", default="false", choices=("true", "false"),
                        help="model.yml's MAIN_RUN: true on a push or dispatch on main")
    parser.add_argument("--out", required=True, help="where the manifest's bytes go, for the steps' --manifest")
    args = parser.parse_args(argv)
    uri = args.manifest.strip() or None
    try:
        refuse_before_go_live(args.source, uri, args.main_run == "true")
        lines = pull(args.source, uri, Path(args.out))
        report(lines, os.environ.get("GITHUB_STEP_SUMMARY"))
    except PullError as exc:
        if exc.__cause__ is not None:  # a bucket or network error: its stack says where
            traceback.print_exception(exc.__cause__, file=sys.stderr)
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # anything else is still a pipeline failure, never exit 1
        traceback.print_exc(file=sys.stderr)
        print(f"::error::pull failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
