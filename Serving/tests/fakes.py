"""A stateful fake of what a rollout talks to (#166, ADR-041): the Vertex registry, the model bucket, the two Cloud
Run services with their revisions and traffic, the registry CLI, docker, git and gcloud.

It is state, not a call recorder. A PATCH that carries a template makes a revision; a PATCH that carries `traffic`
replaces the split (which must add up to 100, as the real API insists); the registry CLI moves the alias in the
same world the REST reads come from. A test therefore asserts what the world looks like after a rollout, and
`invariant_holds` states the rule of ADR-041 from the world alone, with none of the code under test.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import unquote

import cloudrun
import deploy
import rollout

TOKEN = "ya29.SECRET-ACCESS-TOKEN-0123456789"
ID_TOKEN = "eyJ.SECRET-ID-TOKEN.sig"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "a" * 64
TRAINING_DIGEST = "sha256:" + "b" * 64
MLFLOW_RUN_ID = "3f9a1c07d2e84b56a0c1e7d94b2f6a85"
MODEL_BYTES = b"not a real pickle, only bytes that are hashed"

RUN = re.compile(r"https://run\.googleapis\.com/v2/projects/[^/]+/locations/[^/]+/services/([^/?]+)"
                 r"(/revisions)?(?:/([^/?]+))?$")


class Response:
    def __init__(self, body=None, status=200, content=None):
        self.status_code = status
        self.content = content if content is not None else (json.dumps(body).encode() if body is not None else b"")
        self.text = self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content)


class Credentials:
    token = TOKEN


class Cloud:
    """The Google side. It is the `session` of deploy.Api, and the source of every answer."""

    credentials = Credentials()

    def __init__(self, settings: deploy.Settings, serving_version: str = "7"):
        self.settings = settings
        self.names = rollout.service_names(settings)
        self.tick = 0  # a clock for createTime, so revisions sort in the order they were made
        self.files: dict[str, bytes] = {}
        self.versions: dict[str, dict] = {}
        self.add_version("7", "surge-forecast/run-a/abc")
        self.add_version("8", "surge-forecast/run-b/def")
        self.alias = "7"  # the version holding `production`
        self.services = {name: self.make_service(name, routes) for name, routes in settings.services.items()}
        for name in self.services:
            self.make_revision(name, {cloudrun.VERSION_LABEL: serving_version, cloudrun.COMMIT_LABEL: "000000000000"},
                               name=f"{name}-v{serving_version}-0000000-1")
            self.services[name]["traffic"] = [{"type": "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST", "percent": 100}]
        self.calls: list[tuple[str, str, dict]] = []
        self.failures: list[dict] = []  # {"service", "mask", "left"}: a PATCH that answers 500
        self.revision_ready = True
        self.ignore_traffic_in_patch = False  # a service that drops the `traffic` of a PATCH with a template

    # ---- building the world

    def add_version(self, version_id: str, folder: str, image_digest: str | None = TRAINING_DIGEST) -> None:
        files = {"model.joblib": MODEL_BYTES + version_id.encode(), "run.json": b'{"run": 1}'}
        listed = {name: "sha256:" + hashlib.sha256(data).hexdigest() for name, data in files.items()}
        for name, data in files.items():
            self.files[f"{folder}/{name}"] = data
        metadata = {"files": listed, "threshold": 0.3, "mlflow_run_id": MLFLOW_RUN_ID,
                    "training_image_digest": image_digest}
        self.files[f"{folder}/metadata.json"] = json.dumps(metadata).encode()
        self.versions[version_id] = {"folder": folder}

    def make_service(self, name: str, routes: str) -> dict:
        return {"name": name, "routes": routes, "revisions": {}, "latest": None,
                "template": {"serviceAccount": "brt-serving@p.iam.gserviceaccount.com", "labels": {"keep": "me"},
                             "containers": [{"image": "us-docker.pkg.dev/cloudrun/container/hello",
                                             "env": [{"name": "SERVING_ROUTES", "value": routes}],
                                             "resources": {"limits": {"cpu": "1", "memory": "512Mi"}}}]},
                "traffic": []}

    def make_revision(self, service: str, labels: dict, name: str | None = None, image: str | None = None) -> str:
        svc = self.services[service]
        self.tick += 1
        name = name or f"{service}-{self.tick:05d}-xyz"
        svc["revisions"][name] = {"labels": dict(labels), "createTime": f"2026-12-01T00:00:{self.tick:02d}Z",
                                  "image": image or svc["template"]["containers"][0]["image"]}
        svc["latest"] = name
        return name

    # ---- reading the world (the code under test must not use these)

    def serving(self, service: str) -> str:
        """The revision holding 100 percent, from the traffic split."""
        statuses = self.statuses(service)
        (held,) = [s["revision"] for s in statuses if s["percent"] == 100]
        return held

    def serving_version(self, service: str | None = None) -> str | None:
        service = service or self.names.model
        return self.services[service]["revisions"][self.serving(service)]["labels"].get(cloudrun.VERSION_LABEL)

    def invariant_holds(self) -> bool:
        """ADR-041, decision 1: the production alias is the model-version label of the revision serving 100
        percent of brt-model's traffic."""
        return self.alias == self.serving_version()

    def statuses(self, service: str) -> list[dict]:
        svc = self.services[service]
        out = []
        for target in svc["traffic"]:
            revision = svc["latest"] if target["type"].endswith("LATEST") else target["revision"]
            status = {"type": target["type"], "revision": revision, "percent": target["percent"]}
            if target.get("tag"):
                status["tag"] = target["tag"]
                status["uri"] = f"https://{target['tag']}---{service}-123-ue.a.run.app"
            out.append(status)
        return out

    def document(self, service: str) -> dict:
        svc = self.services[service]
        base = f"projects/{self.settings.project}/locations/{self.settings.region}/services/{service}"
        latest = f"{base}/revisions/{svc['latest']}"
        return {"name": base, "uri": f"https://{service}-123-ue.a.run.app", "template": copy.deepcopy(svc["template"]),
                "latestReadyRevision": latest if self.revision_ready else "", "latestCreatedRevision": latest,
                "traffic": copy.deepcopy(svc["traffic"]), "trafficStatuses": self.statuses(service)}

    # ---- the session interface (what deploy.Api calls)

    def request(self, method, url, timeout=None, **kwargs):
        self.calls.append((method, url, copy.deepcopy(kwargs)))
        if "aiplatform.googleapis.com" in url:
            return self.vertex(url, kwargs)
        if "storage.googleapis.com" in url:
            name = unquote(re.search(r"/o/([^?]+)", url).group(1))
            return Response(content=self.files[name]) if name in self.files else Response({"error": {"message": "no"}}, 404)
        match = RUN.match(url)
        if match:
            service, listing, revision = match.groups()
            return self.run_api(method, service, bool(listing), revision, kwargs)
        raise AssertionError(f"unexpected call {method} {url}")

    def vertex(self, url, kwargs):
        if url.endswith("/models"):
            return Response({"models": [{"name": "projects/p/locations/r/models/9"}]})
        versions = []
        for version_id, version in self.versions.items():
            aliases = ["production"] if version_id == self.alias else []
            versions.append({"versionId": version_id, "versionAliases": aliases,
                             "versionDescription": f"files gs://{self.settings.model_bucket}/{version['folder']}/ (metadata.json)"})
        return Response({"models": versions})

    def run_api(self, method, service, listing, revision, kwargs):
        if service not in self.services:
            return Response({"error": {"message": f"no service {service}"}}, 404)
        svc = self.services[service]
        if listing and revision is None:
            items = [{"name": f"projects/p/locations/r/services/{service}/revisions/{n}", "labels": r["labels"],
                      "createTime": r["createTime"]} for n, r in svc["revisions"].items()]
            return Response({"revisions": items})
        if revision is not None:
            if revision not in svc["revisions"]:
                return Response({"error": {"message": f"no revision {revision}"}}, 404)
            found = svc["revisions"][revision]
            return Response({"name": revision, "labels": found["labels"], "createTime": found["createTime"],
                             "conditions": [{"state": "CONDITION_FAILED", "message": "model failed its sha256 check"}]})
        if method == "GET":
            return Response(self.document(service))
        assert method == "PATCH"
        return self.patch(service, kwargs["params"]["updateMask"], kwargs["json"])

    def patch(self, service, mask, body):
        for failure in self.failures:
            if failure["service"] == service and failure["mask"] == mask and failure["left"] > 0:
                failure["left"] -= 1
                return Response({"error": {"message": "internal error (injected)"}}, 500)
        svc = self.services[service]
        fields = set(mask.split(","))
        operation = {"name": "projects/p/locations/r/operations/1", "done": True, "response": {}}
        if "template.containers" in fields:
            template = body["template"]
            svc["template"]["containers"] = copy.deepcopy(template["containers"])
            svc["template"]["labels"] = dict(template["labels"])
            if self.revision_ready is False:
                operation["error"] = {"message": "the container failed to start"}
                return Response(operation)
            if template.get("revision") in svc["revisions"]:
                return Response({"error": {"message": f"revision {template['revision']} already exists"}}, 409)
            self.make_revision(service, template["labels"], name=template.get("revision"),
                               image=template["containers"][0]["image"])
        if "traffic" in fields and not (self.ignore_traffic_in_patch and "template.containers" in fields):
            targets = body["traffic"]
            if sum(t["percent"] for t in targets) != 100:
                return Response({"error": {"message": "traffic must add up to 100"}}, 400)
            for target in targets:
                if target["type"].endswith("REVISION") and target["revision"] not in svc["revisions"]:
                    return Response({"error": {"message": f"no revision {target['revision']}"}}, 400)
            svc["traffic"] = copy.deepcopy(targets)
        return Response(operation)

    def fail_patch(self, service: str, mask: str, times: int = 1) -> None:
        self.failures.append({"service": service, "mask": mask, "left": times})


class Runner:
    """The programs: git, docker, gcloud and the registry CLI. The CLI moves the alias in the Cloud world."""

    def __init__(self, cloud: Cloud, dirty: str = "", cli_fails: bool = False, docker_fails: tuple[str, ...] = (),
                 gcloud_token: str | None = ID_TOKEN, scored: dict | None = None):
        self.cloud, self.dirty, self.cli_fails, self.docker_fails = cloud, dirty, cli_fails, docker_fails
        self.gcloud_token, self.scored = gcloud_token, scored
        self.calls: list[list[str]] = []
        self.envs: list[dict | None] = []

    def run(self, argv, input=None, capture=True, env=None):
        self.calls.append(list(argv))
        self.envs.append(env)
        program = argv[0]
        if program == "git":
            if "fetch" in argv:
                return 0, ""
            if "rev-parse" in argv:
                return 0, COMMIT + "\n"
            return 0, self.dirty
        if program == "gcloud":
            return (0, self.gcloud_token + "\n") if self.gcloud_token else (1, "ERROR: not logged in")
        if argv[0] != "docker" and "registry.py" in argv[1]:
            assert argv[2:4] == ["rollback", "--to"], argv
            if self.cli_fails:
                return 2, "error: no project 2 access"
            self.cloud.alias = argv[4]
            return 0, f"rolled back: production moved to version {argv[4]}"
        if argv[:2] == ["docker", "image"]:
            return 0, f"{deploy.image_ref(self.cloud.settings)}@{DIGEST}\n"
        verb = argv[1]
        if verb in self.docker_fails:
            return 1, f"{verb} failed"
        if verb == "run" and self.scored is not None:
            mount = next(a for a in argv if a.startswith("type=bind") and "target=/out" in a)
            folder = Path(re.search(r"source=([^,]+)", mount).group(1))
            (folder / "expected.json").write_text(json.dumps(self.scored), encoding="utf-8")
        return 0, ""

    def docker(self, verb: str) -> list[list[str]]:
        return [argv for argv in self.calls if argv[0] == "docker" and argv[1] == verb]


class Clock:
    """A clock the fake transport moves: each call costs the milliseconds it was told to."""

    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Transport:
    """The HTTP side of a smoke test, scripted per path. `answers` maps (method, url suffix) to a function
    (body) -> (status, json, detail); `cost` is the milliseconds each call takes, by call number."""

    def __init__(self, clock: Clock, expected: list[dict], version: str, health_status: int = 200,
                 web_status: int = 200, delta: float = 0.0, costs: list[float] | None = None):
        self.clock, self.expected, self.version = clock, expected, version
        self.health_status, self.web_status, self.delta = health_status, web_status, delta
        self.costs = costs or [50.0] * 21
        self.predicts = 0
        self.calls: list[tuple[str, str, str | None]] = []

    def request(self, method, url, token, body=None):
        self.calls.append((method, url, token))
        if url.endswith("/health"):
            status = self.web_status if url.startswith("https://candidate---brt-web") else self.health_status
            return status, {"status": "ok" if status == 200 else "unavailable"}, ""
        assert method == "POST" and url.endswith("/predict") and token, (method, url)
        self.clock.now += self.costs[min(self.predicts, len(self.costs) - 1)] / 1000
        self.predicts += 1
        predictions = [{"unit": e["unit"], "probability": e["probability"] + self.delta, "model_version": self.version}
                       for e in self.expected]
        return 200, {"contract": "predict/v1", "predictions": predictions}, ""
