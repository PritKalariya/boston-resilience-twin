"""The model workflow's data pull (.github/scripts/pull_training_data.py, #167), against a fake bucket.

The compose test service mounts .github, .dvc/config and Data-Pipeline read-only, so these run in CI's
required job. No test reaches Google Cloud Storage or runs DVC: the bucket is a dict and `dvc pull` a recorder.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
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
OLD = b"PAR1 an older version"


class FakeBucket:
    """The data bucket as a dict of URI -> bytes, with the two calls the script makes. broken maps a URI to
    the exception reading it raises; cut_after maps a content path to how many bytes it gives before failing."""

    def __init__(self, objects: dict[str, bytes] | None = None):
        self.objects = dict(objects or {})
        self.broken: dict[str, Exception] = {}
        self.cut_after: dict[str, int] = {}

    def read(self, uri):
        if uri in self.broken:
            raise self.broken[uri]
        return self.objects.get(uri)

    def open(self, uri):
        if uri not in self.objects:
            raise FileNotFoundError(uri)
        if uri in self.cut_after:
            return Cut(self.objects[uri], self.cut_after[uri])
        return io.BytesIO(self.objects[uri])


class Cut(io.BytesIO):
    """A download that fails partway, as a dropped connection does."""

    def __init__(self, content: bytes, after: int):
        super().__init__(content)
        self.after = after

    def read(self, size=-1):
        left = self.after - self.tell()
        if left <= 0:
            raise ConnectionResetError("the connection dropped")
        return super().read(min(size, left) if size > 0 else left)


def canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def entry(content: bytes) -> dict:
    md5 = hashlib.md5(content).hexdigest()
    return {"md5": md5, "size_bytes": len(content), "content_path": f"{REMOTE}/files/md5/{md5[:2]}/{md5[2:]}"}


def manifest(as_of="2026-12-03", catalog: str | None = None, **files) -> bytes:
    """D5's fixture with as_of, the checkout's catalog sha256 (or catalog) and the labels and features
    entries of the given contents."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["as_of"] = as_of
    data["feature_catalog_sha256"] = catalog or P.catalog_sha256(ROOT)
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
    """A checkout with .dvc/config, the feature catalog and old copies of the two files."""
    for path in (Path(".dvc/config"), P.CATALOG):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / path, tmp_path / path)
    for path in P.FILES.values():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(OLD)
    return tmp_path


def old_pair_kept(repo: Path) -> bool:
    """Both files are still the old ones and no .partial file is left."""
    return (all((repo / path).read_bytes() == OLD for path in P.FILES.values())
            and not list(repo.rglob("*.partial")))


class DvcRecorder:
    def __init__(self, code=0):
        self.code, self.calls = code, []

    def __call__(self, args, cwd):
        self.calls.append((args, cwd))
        return SimpleNamespace(returncode=self.code)


def test_the_latest_manifest_s_files_replace_the_old_ones_and_its_bytes_are_kept(repo):
    raw, dvc = manifest(), DvcRecorder()
    out = repo / "artifacts" / "manifest.json"
    lines = P.pull("manifest", None, out, repo, live_bucket(raw), dvc)
    assert (repo / P.FILES["labels"]).read_bytes() == LABELS
    assert (repo / P.FILES["features"]).read_bytes() == FEATURES
    assert out.read_bytes() == raw  # the exact bytes: their sha256 is the data version
    assert lines == [f"data: the manifest {P.MANIFESTS}/2026-12-03.json, data version "
                     f"sha256:{hashlib.sha256(raw).hexdigest()}"]
    assert dvc.calls == [] and not list(repo.rglob("*.partial"))


def test_a_dispatched_manifest_wins_over_the_setting_and_over_latest(repo):
    older = manifest("2026-12-01", labels=b"PAR1 the labels of 12-01")
    bucket = live_bucket()
    bucket.objects[f"{P.MANIFESTS}/2026-12-01.json"] = older
    bucket.objects[entry(b"PAR1 the labels of 12-01")["content_path"]] = b"PAR1 the labels of 12-01"
    out = repo / "manifest.json"
    lines = P.pull("dvc_lock", f"{P.MANIFESTS}/2026-12-01.json", out, repo, bucket, DvcRecorder())
    assert out.read_bytes() == older and (repo / P.FILES["labels"]).read_bytes() == b"PAR1 the labels of 12-01"
    assert "2026-12-01.json" in lines[0]


def test_a_dispatched_dated_manifest_must_hold_its_file_names_as_of(repo):
    bucket = live_bucket()
    bucket.objects[f"{P.MANIFESTS}/2026-12-01.json"] = manifest("2026-12-03")
    with pytest.raises(P.PullError, match="2026-12-01.json holds the manifest of as_of '2026-12-03', not of its "
                                          "file name's date"):
        P.pull("manifest", f"{P.MANIFESTS}/2026-12-01.json", repo / "m.json", repo, bucket, DvcRecorder())
    assert old_pair_kept(repo)


def test_a_dispatched_latest_json_is_recorded_by_its_dated_name(repo):
    lines = P.pull("manifest", LATEST, repo / "m.json", repo, live_bucket(), DvcRecorder())
    assert f"{P.MANIFESTS}/2026-12-03.json" in lines[0]


def test_dvc_lock_pulls_exactly_the_two_files_and_writes_no_manifest(repo):
    out = repo / "manifest.json"
    out.write_bytes(b"left from an earlier run")
    dvc = DvcRecorder()
    lines = P.pull("dvc_lock", None, out, repo, FakeBucket(), dvc)
    assert dvc.calls == [(["dvc", "pull", "Data-Pipeline/data/processed/labels.parquet",
                           "Data-Pipeline/data/processed/features.parquet"], repo)]
    assert not out.exists() and lines == ["data: the git dvc.lock (DATA_SOURCE dvc_lock)"]


@pytest.mark.parametrize("objects", [{}, {f"{P.MANIFESTS}/2026-12-03.json": manifest()}],
                         ids=["no manifest or no bucket", "dated files but no latest.json"])
def test_the_manifest_setting_without_latest_json_fails_and_never_falls_back(repo, objects):
    """A missing or renamed bucket reads as missing objects (gcsfs maps every 404 to FileNotFoundError), so
    there is no fallback that could hide it: DATA_SOURCE manifest needs latest.json (ADR-045)."""
    dvc = DvcRecorder()
    with pytest.raises(P.PullError, match="latest.json does not exist"):
        P.pull("manifest", None, repo / "m.json", repo, FakeBucket(objects), dvc)
    assert dvc.calls == [] and old_pair_kept(repo)


def test_a_failed_dvc_pull_or_an_empty_file_fails(repo):
    with pytest.raises(P.PullError, match="dvc pull of the labels and features failed"):
        P.pull("dvc_lock", None, repo / "m.json", repo, FakeBucket(), DvcRecorder(code=1))
    (repo / P.FILES["features"]).write_bytes(b"")
    with pytest.raises(P.PullError, match="features.parquet is missing or empty after the pull"):
        P.pull("dvc_lock", None, repo / "m.json", repo, FakeBucket(), DvcRecorder())


def test_a_corrupted_features_download_leaves_both_old_files(repo):
    bucket = live_bucket()
    bucket.objects[entry(FEATURES)["content_path"]] = b"PAR1 not the features the manifest names"
    with pytest.raises(P.PullError, match=r"features: the downloaded file has md5 [0-9a-f]{32} and 40 bytes, "
                                          rf"but the manifest lists md5 {entry(FEATURES)['md5']} and 34 bytes"):
        P.pull("manifest", None, repo / "m.json", repo, bucket, DvcRecorder())
    assert old_pair_kept(repo) and not (repo / "m.json").exists()  # the verified labels did not go in alone


def test_a_download_that_fails_partway_leaves_no_partial_and_both_old_files(repo):
    bucket = live_bucket()
    bucket.cut_after[entry(FEATURES)["content_path"]] = 10
    with pytest.raises(P.PullError, match="features: cannot download .*: ConnectionResetError: the connection dropped"):
        P.pull("manifest", None, repo / "m.json", repo, bucket, DvcRecorder())
    assert old_pair_kept(repo)


def test_a_file_missing_from_the_remote_fails(repo):
    bucket = live_bucket()
    del bucket.objects[entry(LABELS)["content_path"]]
    with pytest.raises(P.PullError, match="labels: .* does not exist in the DVC remote"):
        P.pull("manifest", None, repo / "m.json", repo, bucket, DvcRecorder())
    assert old_pair_kept(repo)


def test_a_refused_read_exits_2_naming_the_uri(repo, monkeypatch, capsys):
    bucket = live_bucket()
    bucket.broken[LATEST] = OSError("Forbidden")
    monkeypatch.setattr(P, "ROOT", repo)
    monkeypatch.setattr(P, "Bucket", lambda: bucket)
    assert P.main(["--source", "manifest", "--out", str(repo / "m.json")]) == 2
    err = capsys.readouterr().err
    assert err.startswith("Traceback") and "OSError: Forbidden" in err  # the bucket error's stack, then the line
    assert err.endswith(f"\n::error::cannot read {LATEST}: OSError: Forbidden\n")


def test_any_other_failure_still_exits_2_never_1(monkeypatch, capsys):
    def breaks(source, uri, out):
        raise RuntimeError("something unforeseen")
    monkeypatch.setattr(P, "pull", breaks)
    assert P.main(["--source", "manifest", "--out", "m.json"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("Traceback") and "in breaks" in err  # a bug in the script shows where it is
    assert err.endswith("\n::error::pull failed: RuntimeError: something unforeseen\n")


DATED = "gs://boston-resilience-twin-data/manifests/2026-11-25.json"


def test_a_manifest_dispatched_on_main_is_refused_before_go_live(monkeypatch, capsys):
    monkeypatch.setattr(P, "pull", lambda source, uri, out: pytest.fail("nothing is pulled"))
    assert P.main(["--source", "dvc_lock", "--manifest", DATED, "--main-run", "true", "--out", "m.json"]) == 2
    assert capsys.readouterr().err == (f"::error::a manifest dispatched on main ({DATED}) needs DATA_SOURCE manifest: "
                                       "before go-live, try it with a branch dispatch (docs/runbook/model-ci.md, Go-live)\n")


@pytest.mark.parametrize("args", [
    ["--source", "dvc_lock", "--manifest", DATED, "--main-run", "false"],  # the go-live check, on a branch
    ["--source", "manifest", "--manifest", DATED, "--main-run", "true"],  # a retrain on main after go-live
    ["--source", "dvc_lock", "--main-run", "true"],  # a push to main before go-live
])
def test_a_dispatched_manifest_is_pulled_on_a_branch_or_after_go_live(monkeypatch, args):
    pulled = []
    monkeypatch.setattr(P, "pull", lambda source, uri, out: pulled.append((source, uri)) or ["data: x"])
    assert P.main([*args, "--out", "m.json"]) == 0
    assert pulled == [(args[1], DATED if "--manifest" in args else None)]


@pytest.mark.parametrize("change, message", [
    (lambda b: b.objects.update({LATEST: manifest(labels=b"PAR1 other")}), "latest.json is not byte-identical to"),
    (lambda b: b.objects.update({LATEST: b"[]"}), "latest.json is not a JSON object"),
])
def test_latest_json_must_match_its_dated_file(repo, change, message):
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


def test_a_manifest_built_with_another_catalog_warns(repo):
    lines = P.pull("manifest", None, repo / "m.json", repo, live_bucket(manifest(catalog="ab" * 32)), DvcRecorder())
    assert len(lines) == 2 and lines[1].startswith("warning: the manifest of 2026-12-03 was built with feature "
                                                   "catalog abababababab, not this checkout's")
    assert "stops on an input the features lack" in lines[1]


def test_the_catalog_hash_ignores_line_endings(tmp_path):
    (tmp_path / P.CATALOG).parent.mkdir(parents=True)
    (tmp_path / P.CATALOG).write_bytes(b"feature,group\r\nunit,key\r\n")
    assert P.catalog_sha256(tmp_path) == hashlib.sha256(b"feature,group\nunit,key\n").hexdigest()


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


def test_main_prints_the_lines_and_writes_the_summary(monkeypatch, tmp_path, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(P, "pull", lambda source, uri, out: [f"data: {source} {uri} {out}", "warning: w"])
    assert P.main(["--source", "manifest", "--manifest", " ", "--out", "a/m.json"]) == 0
    assert capsys.readouterr().out == "data: manifest None a/m.json\n::warning::w\n"
    assert summary.read_text(encoding="utf-8") == "### Training data\n- manifest None a/m.json\n- Warning: w\n"


def test_a_summary_that_cannot_be_written_exits_2_after_the_pull(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "no-such-folder" / "summary.md"))
    monkeypatch.setattr(P, "pull", lambda source, uri, out: ["data: the git dvc.lock (DATA_SOURCE dvc_lock)"])
    assert P.main(["--source", "dvc_lock", "--out", "m.json"]) == 2
    assert capsys.readouterr().err.splitlines()[-1].startswith("::error::pull failed: FileNotFoundError")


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
