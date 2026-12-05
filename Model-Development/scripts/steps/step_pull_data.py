"""Step: check the mounted data files and record the data version (#112, ADR-028, ADR-032, #167).

The files are pulled before this step, on the runner, with the CI service account
(.github/scripts/pull_training_data.py: the labels and features a data manifest names, or a
`dvc pull` of the two the git dvc.lock names); the image has no DVC repo and no credentials.
The workflow mounts them read-only: the labels and features parquet files, the feature
catalog and Data-Pipeline/dvc.lock, the four files training reads outside Model-Development
(training.csv: labels, features, feature_catalog, dvc_lock). This step checks each exists
and is readable (a parquet file must start with the PAR1 magic, so a text pointer or an
error page fails here, not in training). Given the pulled `--manifest`, it also checks the
labels' and features' md5 and size against the manifest's. It then writes `data_version.txt`
with the function training uses, training_data.run_data_version: the manifest's sha256, or
without one the sha256 of dvc.lock with LF line endings. A missing, unreadable or mismatched
file exits 2.

Writes: `data_version.txt`.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import step_common as C

PARQUET_MAGIC = b"PAR1"


def check_file(name: str, path: Path, parquet: bool) -> int:
    """The size of a readable, non-empty file; a StepError naming the setting otherwise."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(len(PARQUET_MAGIC))
        size = path.stat().st_size
    except OSError as exc:
        raise C.StepError(f"{name}: cannot read {path}: {exc}") from exc
    if size == 0:
        raise C.StepError(f"{name}: {path} is empty")
    if parquet and head != PARQUET_MAGIC:
        raise C.StepError(f"{name}: {path} is not a parquet file (does not start with PAR1)")
    return size


def check_md5(name: str, path: Path, entry: dict) -> None:
    """The file is the one the manifest names: its md5 and size are the manifest's."""
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    size = path.stat().st_size
    if digest.hexdigest() != entry["md5"] or size != entry["size_bytes"]:
        raise C.StepError(f"{name}: {path} has md5 {digest.hexdigest()} and {size} bytes, but the manifest "
                          f"lists md5 {entry['md5']} and {entry['size_bytes']} bytes")


def step(argv: list[str] | None) -> None:
    artifacts, config, manifest = C.parse_training_args(__doc__.splitlines()[0], argv)
    import training_data

    settings = C.load_settings(config, manifest)
    for name in ("labels", "features", "feature_catalog", "dvc_lock"):
        path = getattr(settings, name)
        size = check_file(name, path, parquet=name in ("labels", "features"))
        print(f"{name}: {path} ({size:,} bytes)")
    if settings.manifest:
        for name, entry in settings.manifest["files"].items():
            check_md5(name, getattr(settings, name), entry)
        print(f"labels and features match the manifest of {settings.manifest['as_of']}")
    version = training_data.run_data_version(settings)
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "data_version.txt").write_text(version + "\n", encoding="utf-8")
    print(f"data version {version}")


def main(argv: list[str] | None = None) -> int:
    return C.run(step, argv)


if __name__ == "__main__":
    sys.exit(main())
