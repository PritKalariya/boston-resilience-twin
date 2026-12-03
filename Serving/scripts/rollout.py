#!/usr/bin/env python3
"""Smoke-test the candidate revisions, move the traffic, undo a rollout and report it (#166, ADR-042).

  python Serving/scripts/rollout.py smoke --expected expected.json --out smoke.json
  python Serving/scripts/rollout.py promote --smoke smoke.json
  python Serving/scripts/rollout.py abort
  python Serving/scripts/rollout.py rollback [--to-revision R]

deploy.py --no-traffic --tag candidate puts a new revision on each service with no traffic. This script then
runs the checks on the candidate URLs, and moves the traffic only when they all pass.

The invariant (ADR-042 decision 1): after every rollout, pass or fail, the registry's `production` alias equals
the model-version label of the brt-model revision holding 100 percent of its traffic. The three commands that
end a rollout (promote, abort, rollback) all finish by enforcing it, through one function.

  smoke      /health on brt-model's candidate URL; the fixture request to /predict, every probability within 1e-9
             of expected.json; the first /predict timed (cold start), then 20 more (warm), whose p95 (nearest
             rank, the 19th of 20 sorted) must not exceed --p95-limit-ms; /health on brt-web's candidate URL.
  promote    both services to 100 percent on their candidate, only on the record of a passing smoke test of those
             same candidates (--smoke is required). If the second move fails the first is put back.
  abort      traffic untouched; `production` goes back to the version serving now.
  rollback   both services to the revisions that served before the current ones (or to --to-revision R, a
             brt-model revision), paired by their labels; then `production` to that version. The documented way
             to undo a deploy by hand.
  expected   score the fixture with the version's recorded training image (no network) into expected.json.
  report     the job summary, the Cloud Logging entry's JSON and the Slack message of one rollout.
  dispatch-failed   the Slack message for a model run whose deploy dispatch failed.

The alias moves go through the registry CLI (Model-Development/scripts/registry.py rollback --to <version>),
never through a call of this script's own. Every Cloud Run call is cloudrun.CloudRun's.

An ID token for brt-model comes from BRT_ID_TOKEN, else from `gcloud auth print-identity-token`. It is never
printed. Exit codes: 0 done, 1 a smoke check failed, 2 anything else went wrong (one line says which step).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import cloudrun
import deploy
from cloudrun import COMMIT_LABEL, PREVIOUS_LABEL, TAG, VERSION_LABEL, CloudRun, DeployError, pages

TOLERANCE = 1e-9
WARM_CALLS = 20
DEFAULT_P95_LIMIT_MS = 1000
REQUEST_TIMEOUT_SECONDS = 60
SLACK_ENV = "SLACK_ALERT_WEBHOOK"
SLACK_TIMEOUT_SECONDS = 10
# docs/contracts in a checkout, /app/contracts in the test image
CONTRACTS = next((p for p in (deploy.ROOT / "docs" / "contracts", deploy.ROOT / "contracts") if p.exists()),
                 deploy.ROOT / "docs" / "contracts")
RUN_FIXTURE = CONTRACTS / "fixtures" / "predict" / "request.json"
SCHEMA = CONTRACTS / "schemas" / "predict-request.schema.json"
SCORER = Path(__file__).resolve().with_name("expected_scores.py")
REGISTRY_CLI = deploy.ROOT / "Model-Development" / "scripts" / "registry.py"
CHECKS = ("health", "predict", "warm_p95", "web_health")


# ---- the services this repository deploys (Serving/deploy.csv)


@dataclass(frozen=True)
class Names:
    model: str
    web: str

    @property
    def both(self) -> tuple[str, str]:
        return (self.model, self.web)


def service_names(settings: deploy.Settings) -> Names:
    by_routes = {routes: name for name, routes in settings.services.items()}
    if set(by_routes) != {"model", "web"} or len(settings.services) != 2:
        raise DeployError("settings", f"deploy.csv must name one service with routes 'model' and one with 'web', "
                                      f"got {settings.services}")
    return Names(model=by_routes["model"], web=by_routes["web"])


# ---- the registry: reads over REST as deploy.py does, the one alias move through the registry CLI


class Registry:
    def __init__(self, settings: deploy.Settings, api, runner: deploy.Runner):
        self.settings, self.api, self.runner = settings, api, runner

    def production(self) -> str | None:
        """The version holding the production alias, or None when no version does."""
        base = f"https://{self.settings.region}-aiplatform.googleapis.com/v1"
        parent = f"projects/{self.settings.project}/locations/{self.settings.region}"
        found = pages(self.api, f"{base}/{parent}/models", "models",
                      {"filter": f'display_name="{self.settings.model_display_name}"'})
        if len(found) != 1:
            raise DeployError("registry", f"{len(found)} registry models are named "
                                          f"{self.settings.model_display_name!r}; expected 1")
        versions = pages(self.api, f"{base}/{found[0]['name']}:listVersions", "models")
        held = [str(v["versionId"]) for v in versions if self.settings.alias_production in v.get("versionAliases", [])]
        if len(held) > 1:
            raise DeployError("registry", f"{len(held)} versions hold {self.settings.alias_production!r}")
        return held[0] if held else None

    def move_production(self, version: str) -> None:
        code, text = self.runner.run([sys.executable, str(REGISTRY_CLI), "rollback", "--to", version])
        if code != 0:
            raise DeployError("alias", f"registry.py rollback --to {version} failed: {text.strip()[-300:]}")
        now = self.production()
        if now != version:
            raise DeployError("alias", f"after the move {self.settings.alias_production} is on {now!r}, not {version}")


class Rollout:
    """Cloud Run and the registry for one run, and the three ways a rollout ends."""

    def __init__(self, settings: deploy.Settings, cloud: CloudRun, registry: Registry, out=print):
        self.settings, self.cloud, self.registry, self.out = settings, cloud, registry, out
        self.names = service_names(settings)

    # ---- the invariant

    def serving_version(self) -> tuple[str, str | None]:
        """(the revision holding 100 percent of brt-model, its model-version label)."""
        revision = CloudRun.serving_revision(self.cloud.get(self.names.model), self.names.model)
        labels = self.cloud.revision(self.names.model, revision).get("labels") or {}
        return revision, labels.get(VERSION_LABEL)

    def enforce_invariant(self) -> dict:
        """Make `production` the version brt-model serves. A serving revision with no usable version (no label,
        or 0, a local model that is not registered) leaves the alias alone: there is nothing to set it to, and
        the disagreement is reported with exit 2."""
        revision, version = self.serving_version()
        alias = self.registry.production()
        if not version or not version.isdigit() or int(version) == 0:
            raise DeployError("invariant", f"the alias {self.settings.alias_production} is on {alias!r} and was left "
                                           f"alone: {self.names.model} revision {revision} serves model version "
                                           f"{version!r}, which is not a registry version")
        moved = alias != version
        if moved:
            self.registry.move_production(version)
        return {"revision": revision, "version": version, "alias_before": alias, "alias_moved": moved}

    # ---- the three endings

    def abort(self) -> dict:
        """Traffic untouched; the alias to the version serving now."""
        result = self.enforce_invariant()
        what = "moved back to" if result["alias_moved"] else "already on"
        self.out(f"abort: traffic untouched; {self.settings.alias_production} {what} version {result['version']} "
                 f"({self.names.model} revision {result['revision']})")
        return result

    def promote(self, smoke_record: object) -> dict:
        """Move both services to their candidate, but only on a smoke record that passed for these candidates.
        The record is checked before any traffic moves: `passed` must be exactly true and `revisions` must name
        the revision tagged candidate on each service now, so a record of an earlier deploy cannot promote a
        later one."""
        documents = {name: self.cloud.get(name) for name in self.names.both}
        previous, candidates = {}, {}
        for name, document in documents.items():
            found = CloudRun.candidate(document)
            if found is None:
                raise DeployError("promote", f"{name} has no revision tagged {TAG!r}: deploy with --no-traffic "
                                             f"--tag {TAG} first")
            previous[name] = CloudRun.serving_revision(document, name)
            candidates[name] = found.revision
            if found.revision == previous[name]:
                raise DeployError("promote", f"{name} revision {found.revision} already serves")
        refusal = smoke_refusal(smoke_record, candidates)
        if refusal:
            raise DeployError("promote", f"refused, nothing moved: {refusal}")
        try:
            for name in self.names.both:
                self.cloud.set_traffic(name, [cloudrun.to_revision(candidates[name], 100)], "promote")
        except DeployError as exc:
            self.undo("promote", exc, previous, candidates)
        result = self.enforce_invariant()
        self.out("promoted: " + ", ".join(f"{name} {previous[name]} -> {candidates[name]}" for name in self.names.both)
                 + f"; {self.settings.alias_production} is version {result['version']}")
        return {"previous": previous, "candidates": candidates, **result}

    def rollback(self, to_revision: str | None) -> dict:
        model = self.names.model
        current = CloudRun.serving_revision(self.cloud.get(model), model)
        if to_revision is None:
            target = (self.cloud.revision(model, current).get("labels") or {}).get(PREVIOUS_LABEL)
            if not target:
                raise DeployError("rollback", f"{model} revision {current} does not say which revision served before "
                                              "it: pass --to-revision with a brt-model revision")
        else:
            target = cloudrun.short_name(to_revision)
        if target == current:
            raise DeployError("rollback", f"{model} revision {target} already serves")
        labels = self.cloud.revision(model, target).get("labels") or {}
        version, commit = labels.get(VERSION_LABEL), labels.get(COMMIT_LABEL)
        if not version or not commit:
            raise DeployError("rollback", f"{model} revision {target} has no {VERSION_LABEL} and {COMMIT_LABEL} "
                                          "labels, so deploy.py did not make it")
        web = self.names.web
        twins = [r for r in self.cloud.revisions(web)
                 if (r.get("labels") or {}).get(VERSION_LABEL) == version and (r.get("labels") or {}).get(COMMIT_LABEL) == commit]
        if not twins:
            raise DeployError("rollback", f"{web} has no revision labelled model-version {version} and git-commit "
                                          f"{commit}, the pair of {model} revision {target}")
        twin = cloudrun.short_name(max(twins, key=lambda r: r.get("createTime", ""))["name"])
        before = {name: CloudRun.serving_revision(self.cloud.get(name), name) for name in self.names.both}
        after = {model: target, web: twin}
        try:
            for name in self.names.both:
                self.cloud.set_traffic(name, [cloudrun.to_revision(after[name], 100)], "rollback")
        except DeployError as exc:
            self.undo("rollback", exc, before, {})
        result = self.enforce_invariant()
        for name in self.names.both:
            self.out(f"rolled back {name}: {before[name]} -> {after[name]}")
        self.out(f"{self.settings.alias_production} is version {result['version']} "
                 f"(was {result['alias_before']})")
        return {"before": before, "after": after, **result}

    # ---- helpers for the two that move traffic

    def restore(self, previous: dict[str, str], candidates: dict[str, str]) -> None:
        """Put every service back on its previous revision, reading what each serves first, so a move that
        reached Cloud Run but reported an error is undone too. A service that cannot be put back is named."""
        failed = []
        for name in reversed(self.names.both):
            try:
                if CloudRun.serving_revision(self.cloud.get(name), name) != previous[name]:
                    targets = [cloudrun.to_revision(previous[name], 100)]
                    if name in candidates:  # a promote keeps its candidate tagged, so a retry has a URL
                        targets.append(cloudrun.to_revision(candidates[name], 0, TAG))
                    self.cloud.set_traffic(name, targets, "restore")
            except DeployError as exc:
                failed.append(f"{name}: {exc}")
        if failed:
            raise DeployError("restore", "traffic could not be put back: " + "; ".join(failed)
                              + ". Run rollout.py rollback --to-revision <revision>")

    def undo(self, step: str, cause: DeployError, previous: dict[str, str], candidates: dict[str, str]) -> None:
        """A move failed: put the traffic back, enforce the invariant on what is there, and raise."""
        try:
            self.restore(previous, candidates)
        except DeployError as again:
            raise DeployError(step, f"{cause}; and {again}") from None
        try:
            self.enforce_invariant()
        except DeployError as exc:
            raise DeployError(step, f"{cause}; traffic was put back on {previous}, but {exc}") from None
        raise DeployError(step, f"{cause}; traffic was put back on {previous}") from None


def smoke_refusal(record: object, candidates: dict[str, str]) -> str:
    """Why `record` (smoke.json) does not license a promotion of `candidates`, or "" when it does."""
    if not isinstance(record, dict):
        return "the smoke record is not a JSON object"
    if record.get("passed") is not True:
        return f"the smoke record did not pass (passed is {record.get('passed')!r})"
    if record.get("revisions") != candidates:
        return (f"the smoke record is of other revisions ({record.get('revisions')!r}) than the candidates "
                f"now tagged ({candidates!r})")
    return ""


def read_smoke(path: str) -> object:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DeployError("promote", f"refused, nothing moved: cannot read the smoke record {path}: {exc}") from None


# ---- smoke: the checks on the candidate URLs


def p95_nearest_rank(values: list[float]) -> float:
    """The nearest-rank 95th percentile: the value at rank ceil(0.95 n) of the sorted list (the 19th of 20)."""
    if not values:
        raise ValueError("no values")
    rank = -(-95 * len(values) // 100)
    return sorted(values)[rank - 1]


class Transport:
    """HTTP calls to a Cloud Run URL. `request` returns (status, parsed JSON or None, detail); status 0 means the
    call did not complete (the detail says why). A fake in the tests replaces it."""

    def request(self, method: str, url: str, token: str | None, body: dict | None = None) -> tuple[int, object, str]:
        import requests

        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = requests.request(method, url, headers=headers, json=body, timeout=REQUEST_TIMEOUT_SECONDS)
        except requests.RequestException as exc:
            return 0, None, f"{type(exc).__name__}"
        try:
            return response.status_code, response.json(), ""
        except ValueError:
            return response.status_code, None, response.text[:200]


def id_token(env: dict[str, str], runner: deploy.Runner) -> str:
    """BRT_ID_TOKEN, else a token from gcloud, so the same command runs by hand."""
    token = (env.get("BRT_ID_TOKEN") or "").strip()
    if token:
        return token
    code, text = runner.run(["gcloud", "auth", "print-identity-token"])
    token = text.strip()
    if code != 0 or not token or "\n" in token:
        raise DeployError("token", "no ID token: set BRT_ID_TOKEN, or log in with gcloud and run "
                                   "`gcloud auth print-identity-token`")
    return token


def compare(expected: list[dict], body: object) -> tuple[bool, float | None, str]:
    """(ok, the largest absolute difference, detail) of a /predict answer against expected.json's rows."""
    predictions = body.get("predictions") if isinstance(body, dict) else None
    if not isinstance(predictions, list):
        return False, None, "the answer has no predictions list"
    units = [p.get("unit") for p in predictions if isinstance(p, dict)]
    if units != [e["unit"] for e in expected]:
        return False, None, f"the answer's units {units} are not the expected {[e['unit'] for e in expected]}, in order"
    worst = 0.0
    for want, got in zip(expected, predictions, strict=True):
        value = got.get("probability")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False, None, f"{want['unit']}: probability {value!r} is not a number"
        difference = abs(want["probability"] - value)
        if not difference <= TOLERANCE:  # also catches NaN
            return False, difference, f"{want['unit']}: probability differs by {difference!r} (tolerance {TOLERANCE})"
        worst = max(worst, difference)
    return True, worst, f"{len(expected)} probabilities within {TOLERANCE}"


def smoke(rollout: Rollout, transport: Transport, token: str, expected: list[dict], request: dict,
          p95_limit_ms: float = DEFAULT_P95_LIMIT_MS, clock=time.perf_counter) -> dict:
    """Run the four checks in order, stop at the first that fails, and return the whole record (smoke.json)."""
    cloud, names = rollout.cloud, rollout.names
    candidates = {}
    for name in names.both:
        found = CloudRun.candidate(cloud.get(name))
        if found is None or not found.url:
            raise DeployError("smoke", f"{name} has no revision tagged {TAG!r}: nothing to test")
        candidates[name] = found
    version = (cloud.revision(names.model, candidates[names.model].revision).get("labels") or {}).get(VERSION_LABEL)
    record = {"passed": False, "failed_check": None, "version": version,
              "revisions": {name: candidates[name].revision for name in names.both},
              "p95_limit_ms": p95_limit_ms, "cold_start_ms": None, "warm_ms": [], "warm_p95_ms": None,
              "max_abs_difference": None, "checks": {}}

    def finish(check: str, ok: bool, detail: str) -> bool:
        record["checks"][check] = {"ok": ok, "detail": detail}
        if not ok:
            record["failed_check"] = f"{check}: {detail}"
        return ok

    model_url = candidates[names.model].url.rstrip("/")
    status, body, detail = transport.request("GET", f"{model_url}/health", token)
    if not finish("health", status == 200 and isinstance(body, dict) and body.get("status") == "ok",
                  f"{names.model} /health answered {status or 'nothing'}" + (f" ({detail})" if detail else "")):
        return record

    def timed() -> tuple[float, int, object, str]:
        started = clock()
        answer = transport.request("POST", f"{model_url}/predict", token, request)
        return (clock() - started) * 1000, *answer

    cold, status, body, detail = timed()
    record["cold_start_ms"] = round(cold, 2)
    if status != 200:
        finish("predict", False, f"{names.model} /predict answered {status or 'nothing'}"
                                 + (f" ({detail})" if detail else ""))
        return record
    ok, worst, text = compare(expected, body)
    record["max_abs_difference"] = worst
    served = {p.get("model_version") for p in body.get("predictions", []) if isinstance(p, dict)} if ok else set()
    if ok and version is not None and served != {version}:
        ok, text = False, f"the answer's model_version {sorted(map(str, served))} is not the candidate's {version!r}"
    if not finish("predict", ok, text):
        return record

    warm = []
    for _ in range(WARM_CALLS):
        elapsed, status, _, detail = timed()
        if status != 200:
            finish("warm_p95", False, f"a warm /predict answered {status or 'nothing'}"
                                      + (f" ({detail})" if detail else ""))
            return record
        warm.append(round(elapsed, 2))
    record["warm_ms"], record["warm_p95_ms"] = warm, p95_nearest_rank(warm)
    if not finish("warm_p95", record["warm_p95_ms"] <= p95_limit_ms,
                  f"warm p95 {record['warm_p95_ms']} ms over {WARM_CALLS} calls, limit {p95_limit_ms} ms"):
        return record

    web_url = candidates[names.web].url.rstrip("/")
    status, body, detail = transport.request("GET", f"{web_url}/health", None)  # brt-web is public
    if not finish("web_health", status == 200 and isinstance(body, dict) and body.get("status") == "ok",
                  f"{names.web} /health answered {status or 'nothing'}" + (f" ({detail})" if detail else "")):
        return record
    record["passed"] = True
    return record


# ---- expected: the version's own training image scores the fixture


def expected_scores(settings: deploy.Settings, session_factory, runner: deploy.Runner, model_dir: Path,
                    request_path: Path, out_path: Path, out=print) -> dict:
    """Write expected.json: the fixture's probabilities from the model's recorded training image, run with no
    network, the model, the request, the schema and the scorer mounted read-only and a folder for the answer."""
    try:
        metadata = json.loads((model_dir / "metadata.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DeployError("expected", f"cannot read {model_dir / 'metadata.json'}: {exc}") from None
    digest = metadata.get("training_image_digest") if isinstance(metadata, dict) else None
    if not isinstance(digest, str) or not deploy.DIGEST.fullmatch(digest):
        raise DeployError("expected", "metadata.json records no training_image_digest, so the version's own "
                                      "training image cannot score the fixture")
    image = f"{settings.training_image}@{digest}"
    session = session_factory(settings.project)
    with tempfile.TemporaryDirectory(prefix="brt-expected-") as scratch:
        result = Path(scratch)
        mounts = [(model_dir / "model.joblib", "/in/model.joblib", True), (request_path, "/in/request.json", True),
                  (SCHEMA, "/in/predict-request.schema.json", True), (SCORER, "/in/expected_scores.py", True),
                  (result, "/out", False)]
        argv = ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp",
                "--user", f"{os.getuid()}:{os.getgid()}"]
        for source, target, readonly in mounts:
            argv += ["--mount", f"type=bind,source={source},target={target}" + (",readonly" if readonly else "")]
        argv += [image, "python", "/in/expected_scores.py", "--model", "/in/model.joblib", "--request",
                 "/in/request.json", "--schema", "/in/predict-request.schema.json", "--out", "/out/expected.json"]
        with deploy.registry_login(runner, session, image.split("/", 1)[0], "expected") as env:
            code, _ = runner.run(["docker", "pull", image], capture=False, env=env)
        if code != 0:
            raise DeployError("expected", f"docker pull {image} failed")
        code, text = runner.run(argv)
        if code != 0:
            raise DeployError("expected", f"scoring in {image} failed: {text.strip()[-300:]}")
        try:
            scored = json.loads((result / "expected.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DeployError("expected", f"the scorer wrote no readable expected.json: {exc}") from None
    request = json.loads(request_path.read_text(encoding="utf-8"))
    if [p["unit"] for p in scored["predictions"]] != [r["unit"] for r in request["rows"]]:
        raise DeployError("expected", "the scorer's units are not the request's, in order")
    record = {"image": image, "model_run_id": metadata.get("mlflow_run_id"), "predictions": scored["predictions"]}
    out_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    out(f"expected: {len(record['predictions'])} probabilities from {image}")
    return record


# ---- reporting: summary, the logging entry's JSON, Slack


def escape(text: str) -> str:
    """Slack's control characters, & first (Model-Development/scripts/steps/step_notify.py)."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def traffic_state(rollout: Rollout, revision: str | None) -> tuple[str, str | None]:
    """(a sentence about the traffic, the revision serving), read from Cloud Run now."""
    try:
        serving = CloudRun.serving_revision(rollout.cloud.get(rollout.names.model), rollout.names.model)
    except DeployError:
        return "the traffic state could not be read: check Cloud Run before anything else", None
    if revision is not None and serving == revision:
        return (f"traffic MOVED: {rollout.names.model} serves the candidate {serving}; "
                "run rollout.py rollback to undo it"), serving
    return f"traffic is unchanged: {rollout.names.model} still serves revision {serving}", serving


def registry_state(rollout: Rollout | None) -> str:
    """What a failed rollout leaves between the registry and Cloud Run: exactly one of three sentences, read now.
    (a) `production` is on the version brt-model serves. (b) it is on another one: run abort. (c) one of the two
    could not be read (no access, or a read failed): run abort once access works."""
    abort = "python Serving/scripts/rollout.py abort"
    if rollout is None:
        return f"the alias could not be read: run {abort} once access works"
    try:
        production = rollout.registry.production()
        _, served = rollout.serving_version()
    except Exception:  # DeployError, a failed credential, an outage: all mean "could not be read"
        return f"the alias could not be read: run {abort} once access works"
    if production is not None and production == served:
        return f"the registry is consistent: production is on version {production}, which is what {rollout.names.model} serves"
    return (f"the registry and serving disagree: production is on {production or 'no version'} but "
            f"{rollout.names.model} serves {served or 'no registry version'}: run {abort}")


def build_report(rollout: Rollout | None, outcome: str, failed_check: str, commit: str, run_url: str,
                 smoke_record: dict | None, abort_outcome: str = "") -> dict:
    smoke_record = smoke_record or {}
    revisions = dict(smoke_record.get("revisions") or {})
    version = smoke_record.get("version")
    traffic, serving = None, None
    if rollout is not None:
        if not revisions and outcome != "pass":  # failed before the smoke test: the candidate, if one was made
            try:
                found = CloudRun.candidate(rollout.cloud.get(rollout.names.model))
                if found is not None:
                    revisions[rollout.names.model] = found.revision
            except DeployError:
                pass
        if outcome != "pass":
            traffic, serving = traffic_state(rollout, revisions.get(rollout.names.model))
    failed = smoke_record.get("failed_check") or failed_check or None
    if outcome != "pass" and abort_outcome == "failure":
        failed = f"{failed}; the abort step failed too" if failed else "the abort step failed"
    return {"outcome": outcome, "version": version, "revisions": revisions, "commit": commit, "run_url": run_url,
            "failed_check": None if outcome == "pass" else failed, "traffic": traffic, "serving_revision": serving,
            "registry": registry_state(rollout) if outcome != "pass" else None,
            "cold_start_ms": smoke_record.get("cold_start_ms"), "warm_p95_ms": smoke_record.get("warm_p95_ms"),
            "p95_limit_ms": smoke_record.get("p95_limit_ms"), "checks": smoke_record.get("checks") or {}}


def summary_markdown(report: dict) -> str:
    rows = [("Outcome", report["outcome"]), ("Model version", report["version"] or "unknown"),
            ("Revisions", ", ".join(f"{k} {v}" for k, v in report["revisions"].items()) or "none"),
            ("Commit", report["commit"] or "unknown"),
            ("First /predict after the deploy", f"{report['cold_start_ms']} ms" if report["cold_start_ms"] is not None else "not measured"),
            ("Warm p95", f"{report['warm_p95_ms']} ms (limit {report['p95_limit_ms']} ms)" if report["warm_p95_ms"] is not None else "not measured")]
    if report["failed_check"]:
        rows.append(("Failed check", report["failed_check"]))
    if report["traffic"]:
        rows.append(("Traffic", report["traffic"]))
    if report["registry"]:
        rows.append(("Registry", report["registry"]))
    lines = ["### Serving rollout", "", "| | |", "|---|---|"] + [f"| {k} | {v} |" for k, v in rows]
    if report["checks"]:
        lines += ["", "| Check | Result | Detail |", "|---|---|---|"]
        lines += [f"| {name} | {'pass' if c['ok'] else 'FAIL'} | {c['detail']} |" for name, c in report["checks"].items()]
    return "\n".join(lines) + "\n"


def slack_text(report: dict) -> str:
    revisions = ", ".join(f"{k} {v}" for k, v in report["revisions"].items()) or "none"
    if report["outcome"] == "pass":
        lines = ["Serving rollout: new model deployed", f"Version: {report['version']}", f"Revisions: {revisions}"]
    else:
        lines = ["Serving rollout: failed", f"Failed check: {report['failed_check'] or 'unknown (see the run)'}",
                 report["traffic"] or "traffic state unknown", f"Registry: {report['registry']}",
                 f"Version: {report['version'] or 'unknown'}"]
    lines += [f"Commit: {report['commit'] or 'unknown'}", f"Run: {report['run_url']}"]
    return escape("\n".join(lines))


def post_slack(text: str, env: dict[str, str], out=print, opener=urllib.request.urlopen) -> bool:
    """Post to the webhook. An empty webhook, one that is not https, or an outage is a warning, never a failure."""
    webhook = (env.get(SLACK_ENV) or "").strip()
    if not webhook:
        out(f"::warning::{SLACK_ENV} is empty (not set): no Slack message sent")
        out(text)
        return False
    if not webhook.startswith("https://"):
        out(f"::warning::{SLACK_ENV} is not an https URL: no Slack message sent")
        return False
    request = urllib.request.Request(webhook, data=json.dumps({"text": text}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    try:
        with opener(request, timeout=SLACK_TIMEOUT_SECONDS) as response:
            response.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        out(f"::warning::Slack post failed ({type(exc).__name__}); the rollout result is unchanged")  # never the URL
        return False
    out("Slack message sent")
    return True


def dispatch_failed_text(version: str, run_url: str) -> str:
    known = version.isdigit()
    return escape("\n".join([
        (f"Model version {version} was promoted in the registry" if known else
         "A new model version was promoted in the registry") + " but its deploy was not started",
        "The registry says production is that version; Cloud Run still serves the previous one until a deploy runs",
        f"Run: {run_url}",
        "Recovery: gh workflow run deploy.yml --ref main -f version="
        + (version if known else "<model_version in the run's champion.json>")]))


# ---- the command line


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser("smoke", help="check the candidate revisions")
    cmd.add_argument("--expected", required=True, help="expected.json, from the `expected` command")
    cmd.add_argument("--request", default=str(RUN_FIXTURE), help="the predict/v1 request to send")
    cmd.add_argument("--p95-limit-ms", type=float, default=DEFAULT_P95_LIMIT_MS)
    cmd.add_argument("--out", default="smoke.json")
    cmd = commands.add_parser("promote", help="move both services to 100 percent on their candidate")
    cmd.add_argument("--smoke", required=True, help="smoke.json of these candidates; it must say passed")
    commands.add_parser("abort", help="leave the traffic, put the alias on the version serving now")
    cmd = commands.add_parser("rollback", help="move both services back to the revisions that served before")
    cmd.add_argument("--to-revision", metavar="R", help="a brt-model revision to go back to")
    cmd = commands.add_parser("expected", help="score the fixture in the version's training image")
    cmd.add_argument("--model-dir", required=True, help="deploy.py --keep's folder (model.joblib, metadata.json)")
    cmd.add_argument("--request", default=str(RUN_FIXTURE))
    cmd.add_argument("--out", default="expected.json")
    cmd = commands.add_parser("report", help="summary, logging JSON and Slack message of one rollout")
    cmd.add_argument("--outcome", required=True, choices=["pass", "fail"])
    cmd.add_argument("--failed-check", default="", help="the workflow step that failed, when smoke.json has none")
    cmd.add_argument("--abort-outcome", default="", help="the abort step's outcome; `failure` is named in the report")
    cmd.add_argument("--commit", default=os.environ.get("GITHUB_SHA", ""))
    cmd.add_argument("--run-url", default="")
    cmd.add_argument("--smoke", default="smoke.json")
    cmd.add_argument("--log-out", default="log_entry.json", help="the Cloud Logging entry's JSON")
    cmd = commands.add_parser("dispatch-failed", help="Slack message: the deploy dispatch of a model run failed")
    cmd.add_argument("--version", required=True)
    cmd.add_argument("--run-url", default="")
    return parser.parse_args(argv)


def make_rollout(settings: deploy.Settings, session_factory, runner: deploy.Runner, step: str, out) -> Rollout:
    session = session_factory(settings.project)
    return Rollout(settings, CloudRun(deploy.Api(session, step), settings.project, settings.region),
                   Registry(settings, deploy.Api(session, "registry"), runner), out)


def run(args, runner: deploy.Runner | None = None, session_factory=deploy.default_session, transport=None,
        clock=time.perf_counter, env: dict[str, str] | None = None, out=print) -> int:
    runner, env = runner or deploy.Runner(), os.environ if env is None else env
    step = args.command
    try:
        if args.command == "dispatch-failed":
            post_slack(dispatch_failed_text(args.version, args.run_url), env, out)
            return 0
        settings = deploy.load_settings()
        if args.command == "expected":
            expected_scores(settings, session_factory, runner, Path(args.model_dir), Path(args.request),
                            Path(args.out), out)
            return 0
        step = "credentials"
        if args.command == "report":
            try:
                rollout = make_rollout(settings, session_factory, runner, args.command, out)
            except Exception as exc:  # a report is still written, with the traffic state unknown
                out(f"warning: Cloud Run could not be read for the report: {type(exc).__name__}")
                rollout = None
        else:
            rollout = make_rollout(settings, session_factory, runner, args.command, out)
        step = args.command
        if args.command == "smoke":
            request = json.loads(Path(args.request).read_text(encoding="utf-8"))
            expected = json.loads(Path(args.expected).read_text(encoding="utf-8"))["predictions"]
            record = smoke(rollout, transport or Transport(), id_token(env, runner), expected, request,
                           args.p95_limit_ms, clock)
            Path(args.out).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            for name, check in record["checks"].items():
                out(f"{name}: {'pass' if check['ok'] else 'FAIL'}: {check['detail']}")
            out(f"cold start {record['cold_start_ms']} ms, warm p95 {record['warm_p95_ms']} ms; "
                f"{'all checks passed' if record['passed'] else 'FAILED: ' + str(record['failed_check'])}")
            return 0 if record["passed"] else 1
        if args.command == "promote":
            rollout.promote(read_smoke(args.smoke))
        elif args.command == "abort":
            rollout.abort()
        elif args.command == "rollback":
            rollout.rollback(args.to_revision)
        else:  # report
            try:
                smoke_record = json.loads(Path(args.smoke).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                smoke_record = None
            report = build_report(rollout, args.outcome, args.failed_check, args.commit, args.run_url, smoke_record,
                                  args.abort_outcome)
            Path(args.log_out).write_text(json.dumps({k: report[k] for k in (
                "outcome", "version", "revisions", "commit", "failed_check", "traffic", "registry", "run_url")}, indent=2) + "\n",
                encoding="utf-8")
            text = summary_markdown(report)
            target = env.get("GITHUB_STEP_SUMMARY")
            if target:
                with open(target, "a", encoding="utf-8") as stream:
                    stream.write(text)
            else:
                out(text)
            post_slack(slack_text(report), env, out)
        return 0
    except DeployError as exc:
        print(f"rollout failed at step {exc.step}: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # any other failure still ends with one line naming the step
        print(f"rollout failed at step {step}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(run(parse()))
