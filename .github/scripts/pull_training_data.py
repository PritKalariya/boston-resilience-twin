"""Pull the two files training reads, from a data manifest or from the git dvc.lock (#167, ADR-045).

Runs on the model workflow's runner, never in the training image, after the Google auth step (the
credentials file it exports is the one gcsfs and DVC pick up):

    python .github/scripts/pull_training_data.py --source manifest [--manifest gs://.../<as_of>.json] --out artifacts/manifest.json

Where the data comes from:
- `--manifest URI`, a dispatch's manifest (monitor.yml sends one with a retrain): that manifest, whatever the source.
- `--source manifest` (model.yml's DATA_SOURCE): manifests/latest.json, checked byte for byte against the
  dated file of its as_of. Before go-live, when the manifests folder holds no file at all, it says so and
  pulls from the git dvc.lock instead. A folder with dated files but no latest.json fails.
- `--source dvc_lock`: the git dvc.lock, the reference backtest (ADR-043): `dvc pull` of the two files.

From a manifest, labels and features are downloaded by their content_path, which must be the md5's object
in the DVC remote of .dvc/config, and each file's md5 and size are checked before it replaces the file
training reads. The manifest's exact bytes go to --out: their sha256 is the run's data version, and the
steps get it as --manifest. From the dvc.lock nothing is written to --out.

Exit codes: 0 pulled, 2 the data cannot be pulled (a message names why).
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
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFESTS = "gs://boston-resilience-twin-data/manifests"  # docs/contracts/data-manifest.md, Location
CONTRACT = "manifest/v1"
SOURCES = ("manifest", "dvc_lock")
# What training reads (training.csv labels and features), keyed by the manifest's files entries.
FILES = {"labels": Path("Data-Pipeline/data/processed/labels.parquet"),
         "features": Path("Data-Pipeline/data/processed/features.parquet")}
MANIFEST_URI = re.compile(re.escape(MANIFESTS) + r"/(\d{4}-\d{2}-\d{2}|latest)\.json")
MD5 = re.compile(r"[0-9a-f]{32}")
CHUNK = 1 << 20


class PullError(Exception):
    """The data cannot be pulled; the message names why."""


class Bucket:
    """The data bucket through gcsfs, which dvc-gs installs on the runner."""

    def __init__(self):
        import gcsfs

        self.fs = gcsfs.GCSFileSystem()

    def read(self, uri: str) -> bytes | None:
        try:
            with self.fs.open(uri, "rb") as handle:
                return handle.read()
        except FileNotFoundError:
            return None

    def any_under(self, prefix: str) -> bool:
        try:
            return bool(self.fs.ls(prefix, detail=False))
        except FileNotFoundError:
            return False

    def open(self, uri: str):
        return self.fs.open(uri, "rb")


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
    """The manifest's labels and features entries, after the checks a download relies on."""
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
    return {"as_of": data["as_of"], "files": entries}


def find_manifest(bucket, uri: str | None) -> tuple[str, bytes] | None:
    """(the dated URI, the manifest's bytes): the given URI, or latest.json checked against its dated file.
    None before go-live: no URI and no manifest at all."""
    if uri:
        if not MANIFEST_URI.fullmatch(uri):
            raise PullError(f"--manifest must be {MANIFESTS}/<YYYY-MM-DD>.json or latest.json, got {uri!r}")
        raw = bucket.read(uri)
        if raw is None:
            raise PullError(f"{uri} does not exist")
        if not uri.endswith("/latest.json"):
            return uri, raw
    else:
        uri = f"{MANIFESTS}/latest.json"
        raw = bucket.read(uri)
        if raw is None:
            if bucket.any_under(MANIFESTS):
                raise PullError(f"{uri} does not exist, but {MANIFESTS}/ holds manifests: the evening run "
                                "writes latest.json with every manifest (#162)")
            return None
    try:
        as_of = json.loads(raw.decode("utf-8")).get("as_of")
    except (ValueError, AttributeError):
        raise PullError(f"{uri} is not a JSON object") from None
    dated = f"{MANIFESTS}/{as_of}.json"
    if not MANIFEST_URI.fullmatch(dated) or bucket.read(dated) != raw:
        raise PullError(f"{uri} is not byte-identical to {dated}, so the data version would be ambiguous")
    return dated, raw


def download(bucket, name: str, entry: dict, target: Path) -> None:
    """The file at entry's content_path into target, only if its md5 and size are the manifest's."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    digest, size = hashlib.md5(), 0
    try:
        with bucket.open(entry["content_path"]) as source, open(partial, "wb") as sink:
            while chunk := source.read(CHUNK):
                digest.update(chunk)
                size += len(chunk)
                sink.write(chunk)
    except FileNotFoundError:
        partial.unlink(missing_ok=True)
        raise PullError(f"{name}: {entry['content_path']} does not exist in the DVC remote") from None
    if digest.hexdigest() != entry["md5"] or size != entry["size_bytes"]:
        partial.unlink()
        raise PullError(f"{name}: the downloaded file has md5 {digest.hexdigest()} and {size} bytes, but the "
                        f"manifest lists md5 {entry['md5']} and {entry['size_bytes']} bytes")
    partial.replace(target)


def pull_dvc_lock(root: Path, run=subprocess.run) -> None:
    """The two files the git dvc.lock names, by `dvc pull` of those two only (never a bare pull)."""
    paths = [str(path) for path in FILES.values()]
    if run(["dvc", "pull", *paths], cwd=root).returncode != 0:
        raise PullError("dvc pull of the labels and features failed")


def pull(source: str, uri: str | None, out: Path, root: Path = ROOT, bucket=None, run=subprocess.run) -> str:
    """Pull the training files; returns a line saying where they came from."""
    if source not in SOURCES:
        raise PullError(f"--source must be one of {list(SOURCES)}, got {source!r}")
    out.unlink(missing_ok=True)
    found = None
    if uri or source == "manifest":
        bucket = bucket or Bucket()
        found = find_manifest(bucket, uri)
    if found is None:
        pull_dvc_lock(root, run)
        why = ("no manifest exists yet, so the git dvc.lock" if source == "manifest"
               else "the git dvc.lock (DATA_SOURCE dvc_lock, the reference backtest)")
        line = f"data: {why}"
    else:
        dated, raw = found
        manifest = check_manifest(raw, dvc_remote(root))
        for name, entry in manifest["files"].items():
            download(bucket, name, entry, root / FILES[name])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        line = f"data: the manifest {dated}, data version sha256:{hashlib.sha256(raw).hexdigest()}"
    for path in FILES.values():
        if not (root / path).is_file() or (root / path).stat().st_size == 0:
            raise PullError(f"{path} is missing or empty after the pull")
    return line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", required=True, choices=SOURCES, help="model.yml's DATA_SOURCE")
    parser.add_argument("--manifest", default="", help="a dispatch's manifest URI; it wins over --source")
    parser.add_argument("--out", required=True, help="where the manifest's bytes go, for the steps' --manifest")
    args = parser.parse_args(argv)
    try:
        line = pull(args.source, args.manifest.strip() or None, Path(args.out))
    except PullError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"### Training data\n- {line.removeprefix('data: ')}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
