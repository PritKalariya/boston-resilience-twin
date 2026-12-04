"""The model workflow's data pull (.github/scripts/pull_training_data.py, #167), against a fake bucket.

The compose test service mounts .github and .dvc/config read-only, so these run in CI's required job.
No test reaches Google Cloud Storage or runs DVC: the bucket is a dict and `dvc pull` a recorder.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "pull_training_data.py"
FIXTURE = ROOT / "docs" / "contracts" / "fixtures" / "manifests" / "2026-11-25.json"

spec = importlib.util.spec_from_file_location("pull_training_data", SCRIPT)
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)

REMOTE = "gs://boston-resilience-twin-data/dvc"
LATEST = f"{P.MANIFESTS}/latest.json"
LABELS, FEATURES = b"PAR1 the labels", b"PAR1 the features, a little longer"


class FakeBucket:
    """The data bucket as a dict of URI -> bytes, with the three calls the script makes."""

    def __init__(self, objects: dict[str, bytes] | None = None):
        self.objects = dict(objects or {})

    def read(self, uri):
        return self.objects.get(uri)

    def any_under(self, prefix):
        return any(uri.startswith(prefix.rstrip("/") + "/") for uri in self.objects)

    def open(self, uri):
        import io

        if uri not in self.objects:
            raise FileNotFoundError(uri)
        return io.BytesIO(self.objects[uri])


def canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def entry(content: bytes) -> dict:
    md5 = hashlib.md5(content).hexdigest()
    return {"md5": md5, "size_bytes": len(content), "content_path": f"{REMOTE}/files/md5/{md5[:2]}/{md5[2:]}"}


def manifest(as_of="2026-12-03", **files) -> bytes:
    """D5's fixture with as_of and the labels and features entries of the given contents."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["as_of"] = as_of
    data["files"]["labels"] = entry(files.get("labels", LABELS))
    data["files"]["features"] = entry(files.get("features", FEATURES))
    return canonical(data)


def live_bucket(raw: bytes | None = None, as_of="2026-12-03") -> FakeBucket:
    """A bucket after an evening run: the dated manifest, latest.json with the same bytes, and the two files."""
    raw = raw or manifest(as_of)
    bucket = FakeBucket({f"{P.MANIFESTS}/{as_of}.json": raw, LATEST: raw})
    for content in (LABELS, FEATURES):
        bucket.objects[entry(content)["content_path"]] = content
    return bucket


@pytest.fixture
def repo(tmp_path):
    """A checkout with .dvc/config and old copies of the two files."""
    (tmp_path / ".dvc").mkdir()
    shutil.copy(ROOT / ".dvc" / "config", tmp_path / ".dvc" / "config")
    for path in P.FILES.values():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(b"PAR1 an older version")
    return tmp_path


class DvcRecorder:
    def __init__(self, code=0):
        self.code, self.calls = code, []

    def __call__(self, args, cwd):
        self.calls.append((args, cwd))
        return SimpleNamespace(returncode=self.code)


def test_the_latest_manifest_s_files_replace_the_old_ones_and_its_bytes_are_kept(repo):
    raw, dvc = manifest(), DvcRecorder()
    out = repo / "artifacts" / "manifest.json"
    line = P.pull("manifest", None, out, repo, live_bucket(raw), dvc)
    assert (repo / P.FILES["labels"]).read_bytes() == LABELS
    assert (repo / P.FILES["features"]).read_bytes() == FEATURES
    assert out.read_bytes() == raw  # the exact bytes: their sha256 is the data version
    assert line == (f"data: the manifest {P.MANIFESTS}/2026-12-03.json, data version "
                    f"sha256:{hashlib.sha256(raw).hexdigest()}")
    assert dvc.calls == [] and not list(repo.rglob("*.partial"))


def test_a_dispatched_manifest_wins_over_the_setting_and_over_latest(repo):
    older = manifest("2026-12-01", labels=b"PAR1 the labels of 12-01")
    bucket = live_bucket()
    bucket.objects[f"{P.MANIFESTS}/2026-12-01.json"] = older
    bucket.objects[entry(b"PAR1 the labels of 12-01")["content_path"]] = b"PAR1 the labels of 12-01"
    out = repo / "manifest.json"
    line = P.pull("dvc_lock", f"{P.MANIFESTS}/2026-12-01.json", out, repo, bucket, DvcRecorder())
    assert out.read_bytes() == older and (repo / P.FILES["labels"]).read_bytes() == b"PAR1 the labels of 12-01"
    assert "2026-12-01.json" in line


def test_a_dispatched_latest_json_is_recorded_by_its_dated_name(repo):
    line = P.pull("manifest", LATEST, repo / "m.json", repo, live_bucket(), DvcRecorder())
    assert f"{P.MANIFESTS}/2026-12-03.json" in line


def test_dvc_lock_pulls_exactly_the_two_files_and_writes_no_manifest(repo):
    out = repo / "manifest.json"
    out.write_bytes(b"left from an earlier run")
    dvc = DvcRecorder()
    line = P.pull("dvc_lock", None, out, repo, FakeBucket(), dvc)
    assert dvc.calls == [(["dvc", "pull", "Data-Pipeline/data/processed/labels.parquet",
                           "Data-Pipeline/data/processed/features.parquet"], repo)]
    assert not out.exists() and "reference backtest" in line


def test_before_go_live_the_manifest_setting_pulls_the_git_dvc_lock(repo):
    dvc = DvcRecorder()
    line = P.pull("manifest", None, repo / "manifest.json", repo, FakeBucket(), dvc)
    assert len(dvc.calls) == 1 and line == "data: no manifest exists yet, so the git dvc.lock"
    assert not (repo / "manifest.json").exists()


def test_a_failed_dvc_pull_or_an_empty_file_fails(repo):
    with pytest.raises(P.PullError, match="dvc pull of the labels and features failed"):
        P.pull("dvc_lock", None, repo / "m.json", repo, FakeBucket(), DvcRecorder(code=1))
    (repo / P.FILES["features"]).write_bytes(b"")
    with pytest.raises(P.PullError, match="features.parquet is missing or empty after the pull"):
        P.pull("dvc_lock", None, repo / "m.json", repo, FakeBucket(), DvcRecorder())


def test_a_corrupted_download_fails_and_leaves_the_old_file(repo):
    bucket = live_bucket()
    bucket.objects[entry(FEATURES)["content_path"]] = b"PAR1 not the features the manifest names"
    with pytest.raises(P.PullError, match=r"features: the downloaded file has md5 [0-9a-f]{32} and 40 bytes, "
                                          rf"but the manifest lists md5 {entry(FEATURES)['md5']} and 34 bytes"):
        P.pull("manifest", None, repo / "m.json", repo, bucket, DvcRecorder())
    assert (repo / P.FILES["features"]).read_bytes() == b"PAR1 an older version"
    assert not list(repo.rglob("*.partial")) and not (repo / "m.json").exists()


def test_a_file_missing_from_the_remote_fails(repo):
    bucket = live_bucket()
    del bucket.objects[entry(LABELS)["content_path"]]
    with pytest.raises(P.PullError, match="labels: .* does not exist in the DVC remote"):
        P.pull("manifest", None, repo / "m.json", repo, bucket, DvcRecorder())


@pytest.mark.parametrize("change, message", [
    (lambda b: b.objects.pop(LATEST), "latest.json does not exist, but .* holds manifests"),
    (lambda b: b.objects.update({LATEST: manifest(labels=b"PAR1 other")}), "latest.json is not byte-identical to"),
    (lambda b: b.objects.update({LATEST: b"[]"}), "latest.json is not a JSON object"),
])
def test_latest_json_must_exist_and_match_its_dated_file(repo, change, message):
    bucket = live_bucket()
    change(bucket)
    with pytest.raises(P.PullError, match=message):
        P.pull("manifest", None, repo / "m.json", repo, bucket, DvcRecorder())


@pytest.mark.parametrize("uri, message", [
    ("gs://another-bucket/manifests/2026-12-03.json", "--manifest must be"),
    (f"{P.MANIFESTS}/2026-12-03.json.bak", "--manifest must be"),
    (f"{P.MANIFESTS}/2026-11-30.json", "2026-11-30.json does not exist"),
])
def test_a_dispatched_manifest_must_be_one_of_ours_and_exist(repo, uri, message):
    with pytest.raises(P.PullError, match=message):
        P.pull("manifest", uri, repo / "m.json", repo, live_bucket(), DvcRecorder())


def _with(field, value):
    data = json.loads(manifest())
    target = data
    *path, last = field.split(".")
    for part in path:
        target = target[part]
    if value is None:
        target.pop(last)
    else:
        target[last] = value
    return canonical(data)


@pytest.mark.parametrize("raw, message", [
    (b"not json", "the manifest is not JSON"),
    (_with("contract", "manifest/v2"), "is not a manifest/v1 data manifest"),
    (_with("files.labels", None), "has no files.labels"),
    (_with("files.features.md5", "ABC"), "files.features.md5 is not 32 lowercase hex"),
    (_with("files.labels.size_bytes", 1.5), "files.labels.size_bytes is not a positive integer"),
    (_with("files.labels.size_bytes", True), "files.labels.size_bytes is not a positive integer"),
    (_with("files.labels.content_path", "gs://elsewhere/files/md5/aa/bb"), "is not the DVC remote's object for its md5"),
])
def test_a_manifest_that_cannot_name_its_files_fails(raw, message):
    with pytest.raises(P.PullError, match=message):
        P.check_manifest(raw, REMOTE)


def test_a_bad_as_of_fails():
    with pytest.raises(P.PullError, match="as_of is not a date"):
        P.check_manifest(_with("as_of", "soon"), REMOTE)


def test_the_remote_is_read_from_dvc_config(tmp_path):
    assert P.dvc_remote(ROOT) == REMOTE
    (tmp_path / ".dvc").mkdir()
    (tmp_path / ".dvc" / "config").write_text("[core]\n    remote = gcs\n", encoding="utf-8")
    with pytest.raises(P.PullError, match="names no gs:// url"):
        P.dvc_remote(tmp_path)


def test_the_d5_fixture_passes_the_checks():
    checked = P.check_manifest(FIXTURE.read_bytes(), REMOTE)
    assert checked["as_of"] == "2026-11-25" and set(checked["files"]) == {"labels", "features"}


def test_an_unknown_source_fails(repo):
    with pytest.raises(P.PullError, match="--source must be one of"):
        P.pull("latest", None, repo / "m.json", repo, FakeBucket(), DvcRecorder())


def test_main_prints_the_line_and_writes_the_summary(repo, monkeypatch, tmp_path, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(P, "pull", lambda source, uri, out: f"data: {source} {uri} {out}")
    assert P.main(["--source", "manifest", "--manifest", " ", "--out", "a/m.json"]) == 0
    assert capsys.readouterr().out == "data: manifest None a/m.json\n"
    assert summary.read_text(encoding="utf-8") == "### Training data\n- manifest None a/m.json\n"


def test_main_exits_2_with_the_reason(monkeypatch, capsys):
    def fails(source, uri, out):
        raise P.PullError("no data")
    monkeypatch.setattr(P, "pull", fails)
    assert P.main(["--source", "dvc_lock", "--out", "m.json"]) == 2
    assert capsys.readouterr().err == "::error::no data\n"


def test_without_a_bucket_given_the_one_gcsfs_bucket_finds_and_downloads(repo, monkeypatch):
    """The workflow passes no bucket: the gcsfs one is made once and used for the manifest and the files."""
    made = []
    monkeypatch.setattr(P, "Bucket", lambda: made.append(1) or live_bucket())
    P.pull("manifest", None, repo / "m.json", repo, run=DvcRecorder())
    assert made == [1] and (repo / P.FILES["labels"]).read_bytes() == LABELS


def test_the_git_lock_needs_no_bucket(repo, monkeypatch):
    def no_bucket():
        raise AssertionError("dvc_lock must not touch gcsfs")
    monkeypatch.setattr(P, "Bucket", no_bucket)
    P.pull("dvc_lock", None, repo / "m.json", repo, run=DvcRecorder())
