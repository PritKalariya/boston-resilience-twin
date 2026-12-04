"""Serving/scripts/rollout.py and deploy.py --no-traffic (#166, ADR-042), against a stateful fake world.

Every test that ends a rollout asserts the invariant of ADR-042 decision 1 from the world alone: the registry's
`production` alias equals the model-version label of the brt-model revision holding 100 percent of its traffic.
No test records calls and compares them with a script: the world is read after the run.
"""

from __future__ import annotations

import json

import cloudrun
import deploy
import fakes
import pytest
import rollout
from conftest import FIXTURES

MODEL, WEB = "brt-model", "brt-web"


@pytest.fixture
def settings():
    return deploy.load_settings()


@pytest.fixture
def cloud(settings):
    return fakes.Cloud(settings)  # serving version 7, alias on 7: the invariant holds before anything happens


@pytest.fixture
def runner(cloud):
    return fakes.Runner(cloud)


@pytest.fixture
def expected():
    response = json.loads((FIXTURES / "predict" / "response.json").read_text(encoding="utf-8"))
    return [{"unit": p["unit"], "probability": p["probability"]} for p in response["predictions"]]


@pytest.fixture
def request_body():
    return json.loads((FIXTURES / "predict" / "request.json").read_text(encoding="utf-8"))


def deploy_candidate(cloud, runner, tmp_path, version="8", set_champion=True):
    """What the workflow does before the smoke test. `set_champion` is model.yml's Set champion step: the alias
    moves to the new version before the deploy, so the world is out of agreement until the rollout ends."""
    if set_champion:
        cloud.alias = version
    args = deploy.parse(["--version", version, "--no-traffic", "--tag", "candidate", "--keep", str(tmp_path / "model")])
    assert deploy.run(args, runner=runner, session_factory=lambda project: cloud) == 0


@pytest.fixture
def ro(settings, cloud, runner):
    """A Rollout over the fake world."""
    api = deploy.Api(cloud, "test")
    return rollout.Rollout(settings, cloudrun.CloudRun(api, settings.project, settings.region),
                           rollout.Registry(settings, api, runner), out=lambda *a: None)


def smoke(ro, cloud, expected, request_body, version="8", **kwargs):
    clock = fakes.Clock()
    transport = fakes.Transport(clock, expected, version, **{k: v for k, v in kwargs.items() if k != "limit"})
    record = rollout.smoke(ro, transport, fakes.ID_TOKEN, expected, request_body, kwargs.get("limit", 1000), clock)
    return record, transport


def ok_smoke(cloud):
    """The smoke.json of a passing test of the candidates tagged now."""
    found = {name: cloudrun.CloudRun.candidate(cloud.document(name)) for name in cloud.services}
    return {"passed": True, "revisions": {name: c.revision for name, c in found.items() if c}}


def serving(cloud):
    return {name: cloud.serving(name) for name in cloud.services}


# ---- deploy.py --no-traffic


def test_a_no_traffic_deploy_makes_a_tagged_revision_and_moves_no_traffic(cloud, runner, tmp_path):
    before = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    assert serving(cloud) == before
    for name in cloud.services:
        document = cloud.document(name)
        candidate = cloudrun.CloudRun.candidate(document)
        assert candidate.revision != before[name] and candidate.url.startswith(f"https://candidate---{name}")
        labels = cloud.services[name]["revisions"][candidate.revision]["labels"]
        assert labels == {"keep": "me", "model-version": "8", "git-commit": fakes.COMMIT[:12],
                          "previous-revision": before[name]}
        assert candidate.revision.startswith(f"{name}-v8-{fakes.COMMIT[:7]}-")
    assert cloud.invariant_holds() is False  # Set champion moved the alias; the rollout has not ended


def test_a_second_deploy_moves_the_tag_to_the_new_revision(cloud, runner, tmp_path, monkeypatch):
    deploy_candidate(cloud, runner, tmp_path)
    monkeypatch.setattr(deploy.time, "time", lambda: 2_000_000_000)  # a later second: a revision name is unique
    first = cloudrun.CloudRun.candidate(cloud.document(MODEL))
    deploy.run(deploy.parse(["--version", "8", "--no-traffic", "--tag", "candidate", "--keep", str(tmp_path / "m")]),
               runner=runner, session_factory=lambda project: cloud)
    second = cloudrun.CloudRun.candidate(cloud.document(MODEL))
    assert second.revision != first.revision
    tagged = [s for s in cloud.statuses(MODEL) if s.get("tag") == "candidate"]
    assert len(tagged) == 1  # the tag moved, it was not duplicated
    assert second.url == first.url  # the candidate URL does not change


def test_the_patch_pins_the_serving_revision_in_the_same_call_that_makes_the_new_one(cloud, runner, tmp_path):
    before = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    patches = [(url, kw) for method, url, kw in cloud.calls if method == "PATCH"]
    assert len(patches) == 2
    for url, kwargs in patches:
        name = url.rsplit("/", 1)[-1]
        assert kwargs["params"] == {"updateMask": "template.labels,template.containers,template.revision,traffic"}
        body = kwargs["json"]
        pinned, new = body["traffic"]
        assert pinned == {"type": cloudrun.TARGET_REVISION, "revision": before[name], "percent": 100}
        assert new == {"type": cloudrun.TARGET_REVISION, "revision": body["template"]["revision"], "percent": 0,
                       "tag": "candidate"}
        assert body["template"]["containers"][0]["env"] == [{"name": "SERVING_ROUTES", "value": cloud.services[name]["routes"]}]


def test_a_service_that_moves_traffic_anyway_fails_the_deploy(cloud, runner, tmp_path, capsys):
    cloud.ignore_traffic_in_patch = True
    args = deploy.parse(["--version", "8", "--no-traffic", "--tag", "candidate", "--keep", str(tmp_path / "m")])
    assert deploy.run(args, runner=runner, session_factory=lambda project: cloud) == 2
    assert "deploy failed at step deploy" in capsys.readouterr().err


def test_tag_without_no_traffic_is_refused(capsys):
    with pytest.raises(SystemExit):
        deploy.parse(["--tag", "candidate"])
    assert "--tag needs --no-traffic" in capsys.readouterr().err


def test_without_the_flags_a_deploy_still_changes_no_traffic_field(cloud, runner, tmp_path):
    args = deploy.parse(["--version", "8", "--keep", str(tmp_path / "m")])
    assert deploy.run(args, runner=runner, session_factory=lambda project: cloud) == 0
    patches = [kw for method, url, kw in cloud.calls if method == "PATCH"]
    assert all(kw["params"] == {"updateMask": "template.labels,template.containers"} and "traffic" not in kw["json"]
               for kw in patches)


# ---- naming and p95


def test_revision_names_start_with_the_service_and_differ_by_stamp():
    first = cloudrun.revision_name("brt-model", "12", fakes.COMMIT, 100)
    assert first == f"brt-model-v12-{fakes.COMMIT[:7]}-100" and len(first) < 63
    assert cloudrun.revision_name("brt-model", "12", fakes.COMMIT, 101) != first
    assert cloudrun.short_name("projects/p/locations/r/services/s/revisions/s-1") == "s-1"
    assert cloudrun.to_revision("a/b/c", 0, "candidate") == {"type": cloudrun.TARGET_REVISION, "revision": "c",
                                                             "percent": 0, "tag": "candidate"}


def test_nearest_rank_p95_of_a_known_list():
    values = list(range(1, 21))  # 1..20: the 19th of 20 sorted is 19
    assert rollout.p95_nearest_rank(values) == 19
    assert rollout.p95_nearest_rank(list(reversed(values))) == 19  # order does not matter
    assert rollout.p95_nearest_rank([5.0]) == 5.0
    assert rollout.p95_nearest_rank(list(range(1, 11))) == 10  # ceil(9.5) = 10th of 10
    assert rollout.p95_nearest_rank([1] * 19 + [900]) == 1  # one outlier of 20 is above the 19th
    with pytest.raises(ValueError):
        rollout.p95_nearest_rank([])


# ---- the pass path


def test_the_pass_path_moves_both_services_and_the_invariant_holds(cloud, runner, ro, expected, request_body, tmp_path):
    old = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    record, transport = smoke(ro, cloud, expected, request_body)
    assert record["passed"] and record["failed_check"] is None and record["version"] == "8"
    assert record["cold_start_ms"] == 50.0 and record["warm_p95_ms"] == 50.0 and len(record["warm_ms"]) == 20
    assert list(record["checks"]) == ["health", "predict", "warm_p95", "web_health"]
    assert transport.predicts == 21 and serving(cloud) == old  # the smoke test moved nothing
    ro.promote(ok_smoke(cloud))
    new = serving(cloud)
    assert all(new[name] != old[name] for name in new)
    assert cloud.serving_version(MODEL) == cloud.serving_version(WEB) == "8"
    assert cloud.alias == "8" and cloud.invariant_holds()
    assert cloudrun.CloudRun.candidate(cloud.document(MODEL)) is None  # the tag leaves a revision that serves
    assert runner.docker("run") == []


def test_a_promote_of_a_version_not_in_the_alias_moves_the_alias_through_the_registry_cli(cloud, runner, ro, tmp_path):
    deploy_candidate(cloud, runner, tmp_path, "8", set_champion=False)  # alias still on 7: a by-hand dispatch of 8
    ro.promote(ok_smoke(cloud))
    assert cloud.alias == "8" and cloud.invariant_holds()
    (call,) = [argv for argv in runner.calls if argv[0] != "docker" and "registry.py" in argv[1]]
    assert call[2:] == ["rollback", "--to", "8"]


def test_smoke_sends_the_token_only_to_brt_model_and_never_prints_it(cloud, runner, ro, expected, request_body, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    record, transport = smoke(ro, cloud, expected, request_body)
    assert record["passed"]
    for method, url, token in transport.calls:
        assert (token == fakes.ID_TOKEN) == (MODEL in url), (url, token)
    assert fakes.ID_TOKEN not in json.dumps(record)


# ---- the fail paths: one per check, each with the traffic unchanged and the invariant held after abort


def end_with_abort(cloud, ro, old):
    ro.abort()
    assert serving(cloud) == old
    assert cloud.alias == "7" and cloud.invariant_holds()


def test_a_failing_health_check_fails_the_smoke_test_and_abort_keeps_the_traffic(
        cloud, runner, ro, expected, request_body, tmp_path):
    old = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    record, transport = smoke(ro, cloud, expected, request_body, health_status=503)
    assert not record["passed"] and record["failed_check"].startswith("health:")
    assert transport.predicts == 0  # it stopped at the first failure
    end_with_abort(cloud, ro, old)


def test_a_difference_over_1e_9_fails_the_smoke_test(cloud, runner, ro, expected, request_body, tmp_path):
    old = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    record, _ = smoke(ro, cloud, expected, request_body, delta=2e-9)
    assert not record["passed"] and record["failed_check"].startswith("predict:") and "differs by" in record["failed_check"]
    assert record["cold_start_ms"] == 50.0  # the first call was timed before the check
    end_with_abort(cloud, ro, old)


def test_a_difference_within_1e_9_passes(cloud, runner, ro, expected, request_body, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    record, _ = smoke(ro, cloud, expected, request_body, delta=5e-10)
    assert record["passed"] and 0 < record["max_abs_difference"] <= 1e-9


def test_a_warm_p95_over_the_limit_fails_the_smoke_test(cloud, runner, ro, expected, request_body, tmp_path):
    old = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    costs = [3000.0] + [100.0] * 17 + [1500.0, 1500.0, 1500.0, 1500.0]  # cold start, then 20 warm: 4 over 1000 ms
    record, _ = smoke(ro, cloud, expected, request_body, costs=costs)
    assert record["cold_start_ms"] == 3000.0  # a slow cold start alone is not a failure
    assert not record["passed"] and record["failed_check"].startswith("warm_p95:")
    assert record["warm_p95_ms"] == 1500.0 and "limit 1000" in record["failed_check"]
    end_with_abort(cloud, ro, old)


def test_one_slow_warm_call_in_twenty_is_not_over_the_p95(cloud, runner, ro, expected, request_body, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    costs = [3000.0] + [100.0] * 19 + [5000.0]  # the 20th of 20 sorted is above the nearest-rank 19th
    record, _ = smoke(ro, cloud, expected, request_body, costs=costs)
    assert record["passed"] and record["warm_p95_ms"] == 100.0


def test_a_failing_web_health_check_fails_the_smoke_test(cloud, runner, ro, expected, request_body, tmp_path):
    old = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    record, _ = smoke(ro, cloud, expected, request_body, web_status=503)
    assert not record["passed"] and record["failed_check"].startswith("web_health:")
    assert record["checks"]["predict"]["ok"] and record["checks"]["warm_p95"]["ok"]
    end_with_abort(cloud, ro, old)


def test_a_candidate_that_answers_as_another_version_fails(cloud, runner, ro, expected, request_body, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    record, _ = smoke(ro, cloud, expected, request_body, version="7")
    assert not record["passed"] and "model_version" in record["failed_check"]


def test_smoke_without_a_candidate_is_an_error(cloud, ro, expected, request_body):
    with pytest.raises(deploy.DeployError, match="nothing to test"):
        smoke(ro, cloud, expected, request_body)


def test_a_wrong_unit_order_or_a_non_number_is_a_difference(expected):
    ok, _, text = rollout.compare(expected, {"predictions": list(reversed([dict(e) for e in expected]))})
    assert not ok and "in order" in text
    ok, _, text = rollout.compare(expected, {"predictions": [{**e, "probability": "0.1"} for e in expected]})
    assert not ok and "not a number" in text
    ok, _, text = rollout.compare(expected, {"predictions": [{**e, "probability": float("nan")} for e in expected]})
    assert not ok
    ok, _, text = rollout.compare(expected, {"nope": 1})
    assert not ok and "no predictions" in text


# ---- abort


def test_abort_with_a_serving_version_of_0_leaves_the_alias_and_exits_non_zero(settings, capsys):
    cloud = fakes.Cloud(settings, serving_version="0")  # a local model, not registered
    cloud.alias = "8"
    api = deploy.Api(cloud, "test")
    ro = rollout.Rollout(settings, cloudrun.CloudRun(api, settings.project, settings.region),
                         rollout.Registry(settings, api, fakes.Runner(cloud)))
    with pytest.raises(deploy.DeployError, match="left alone"):
        ro.abort()
    assert cloud.alias == "8"  # untouched
    code = rollout.run(rollout.parse(["abort"]), runner=fakes.Runner(cloud), session_factory=lambda project: cloud)
    assert code == 2 and cloud.alias == "8"
    err = capsys.readouterr().err
    assert "rollout failed at step invariant" in err and "'8'" in err and "'0'" in err


def test_abort_with_no_version_label_leaves_the_alias(settings):
    cloud = fakes.Cloud(settings)
    for name in cloud.services:
        cloud.services[name]["revisions"][cloud.serving(name)]["labels"] = {}  # the placeholder revision
    cloud.alias = "8"
    code = rollout.run(rollout.parse(["abort"]), runner=fakes.Runner(cloud), session_factory=lambda project: cloud)
    assert code == 2 and cloud.alias == "8"


def test_abort_when_the_alias_already_agrees_moves_nothing(cloud, runner, ro):
    ro.abort()
    assert cloud.alias == "7" and not [c for c in runner.calls if "registry.py" in " ".join(c)]


def test_a_failing_registry_cli_is_an_error_not_a_silent_disagreement(cloud, ro, settings):
    cloud.alias = "8"
    broken = fakes.Runner(cloud, cli_fails=True)
    api = deploy.Api(cloud, "test")
    bad = rollout.Rollout(settings, cloudrun.CloudRun(api, settings.project, settings.region),
                          rollout.Registry(settings, api, broken), out=lambda *a: None)
    with pytest.raises(deploy.DeployError, match="registry.py rollback --to 7 failed"):
        bad.abort()
    assert cloud.alias == "8"


# ---- promote, when its second move fails


def test_promote_puts_the_first_service_back_when_the_second_move_fails(cloud, runner, ro, tmp_path):
    old = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    cloud.fail_patch(WEB, "traffic")
    with pytest.raises(deploy.DeployError, match="internal error"):
        ro.promote(ok_smoke(cloud))
    assert serving(cloud) == old  # brt-model moved first and was put back
    assert cloud.alias == "7" and cloud.invariant_holds()
    for name in cloud.services:  # the candidate is still tagged, so the smoke test can be run again
        assert cloudrun.CloudRun.candidate(cloud.document(name)) is not None


def test_promote_when_the_first_move_fails_moves_nothing(cloud, runner, ro, tmp_path):
    old = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    cloud.fail_patch(MODEL, "traffic")
    with pytest.raises(deploy.DeployError):
        ro.promote(ok_smoke(cloud))
    assert serving(cloud) == old and cloud.alias == "7" and cloud.invariant_holds()


def test_promote_that_cannot_put_the_first_move_back_says_so(cloud, runner, ro, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    cloud.fail_patch(WEB, "traffic")
    original = cloud.patch

    def patch(service, mask, body):  # the model's move works, its put-back (two targets: the old and the tag) does not
        if service == MODEL and mask == "traffic" and len(body["traffic"]) == 2:
            return fakes.Response({"error": {"message": "internal error (injected)"}}, 500)
        return original(service, mask, body)

    cloud.patch = patch
    with pytest.raises(deploy.DeployError, match="traffic could not be put back"):
        ro.promote(ok_smoke(cloud))


def test_promote_without_a_candidate_is_an_error(ro):
    with pytest.raises(deploy.DeployError, match="no revision tagged 'candidate'"):
        ro.promote({"passed": True, "revisions": {}})


def test_promote_twice_is_an_error_not_a_noop(cloud, runner, ro, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    ro.promote(ok_smoke(cloud))
    with pytest.raises(deploy.DeployError, match="no revision tagged"):
        ro.promote(ok_smoke(cloud))


# ---- promote is tied to a passing smoke test


def refused(cloud, ro, record, expect):
    """promote refuses `record` before any move: traffic and alias are as they were."""
    old, alias = serving(cloud), cloud.alias
    with pytest.raises(deploy.DeployError, match=f"refused, nothing moved: {expect}"):
        ro.promote(record)
    assert serving(cloud) == old and cloud.alias == alias
    assert not [c for c in cloud.calls if c[0] == "PATCH" and c[2]["params"]["updateMask"] == "traffic"]


def test_promote_refuses_a_smoke_record_that_did_not_pass(cloud, runner, ro, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    good = ok_smoke(cloud)
    refused(cloud, ro, {**good, "passed": False}, "the smoke record did not pass")
    for not_true in ("true", 1, None):  # only the JSON value true is a pass
        refused(cloud, ro, {**good, "passed": not_true}, "the smoke record did not pass")
    refused(cloud, ro, {"revisions": good["revisions"]}, "the smoke record did not pass")
    refused(cloud, ro, ["passed"], "the smoke record is not a JSON object")


def test_promote_refuses_a_stale_smoke_record(cloud, runner, ro, tmp_path, monkeypatch):
    deploy_candidate(cloud, runner, tmp_path)
    stale = ok_smoke(cloud)  # the record of the first candidates
    monkeypatch.setattr(deploy.time, "time", lambda: 2_000_000_000)
    deploy_candidate(cloud, runner, tmp_path / "again", set_champion=False)  # the tag moves to newer revisions
    assert stale != ok_smoke(cloud)
    refused(cloud, ro, stale, "the smoke record is of other revisions")
    ro.promote(ok_smoke(cloud))  # the record of the current candidates promotes them
    assert cloud.alias == "8" and cloud.invariant_holds()


def test_promote_refuses_a_record_naming_only_one_service(cloud, runner, ro, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    good = ok_smoke(cloud)
    refused(cloud, ro, {"passed": True, "revisions": {MODEL: good["revisions"][MODEL]}}, "the smoke record is of other")


def test_the_promote_command_needs_a_smoke_file_that_reads_and_passed(cloud, runner, tmp_path, capsys):
    deploy_candidate(cloud, runner, tmp_path)
    old, alias = serving(cloud), cloud.alias

    def go(*argv):
        return rollout.run(rollout.parse(["promote", *argv]), runner=runner, session_factory=lambda project: cloud)

    with pytest.raises(SystemExit):  # --smoke is required
        rollout.parse(["promote"])
    assert go("--smoke", str(tmp_path / "missing.json")) == 2
    assert "refused, nothing moved: cannot read the smoke record" in capsys.readouterr().err
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    assert go("--smoke", str(tmp_path / "bad.json")) == 2
    (tmp_path / "failed.json").write_text(json.dumps({**ok_smoke(cloud), "passed": False}), encoding="utf-8")
    assert go("--smoke", str(tmp_path / "failed.json")) == 2
    assert "refused, nothing moved: the smoke record did not pass" in capsys.readouterr().err
    assert serving(cloud) == old and cloud.alias == alias
    (tmp_path / "ok.json").write_text(json.dumps(ok_smoke(cloud)), encoding="utf-8")
    assert go("--smoke", str(tmp_path / "ok.json")) == 0 and cloud.invariant_holds()


# ---- rollback


def promote_version(cloud, runner, ro, tmp_path, version):
    deploy_candidate(cloud, runner, tmp_path, version)
    ro.promote(ok_smoke(cloud))


def test_rollback_by_default_returns_both_services_and_the_alias(cloud, runner, ro, tmp_path):
    old = serving(cloud)
    promote_version(cloud, runner, ro, tmp_path, "8")
    assert cloud.alias == "8"
    ro.rollback(None)
    assert serving(cloud) == old
    assert cloud.serving_version(MODEL) == cloud.serving_version(WEB) == "7"
    assert cloud.alias == "7" and cloud.invariant_holds()


def test_rollback_to_a_named_revision_pairs_the_web_revision_by_labels(cloud, runner, ro, tmp_path):
    cloud.add_version("9", "surge-forecast/run-c/ghi")
    first = serving(cloud)
    promote_version(cloud, runner, ro, tmp_path, "8")
    middle = serving(cloud)
    promote_version(cloud, runner, ro, tmp_path / "again", "9")
    assert cloud.alias == "9"
    ro.rollback(middle[MODEL])  # two steps back is not the default; the model revision names it
    assert serving(cloud) == middle and cloud.alias == "8" and cloud.invariant_holds()
    ro.rollback(first[MODEL])
    assert serving(cloud) == first and cloud.alias == "7" and cloud.invariant_holds()


def test_rollback_to_the_full_name_of_a_revision_works_too(cloud, runner, ro, tmp_path):
    old = serving(cloud)
    promote_version(cloud, runner, ro, tmp_path, "8")
    ro.rollback(f"projects/p/locations/r/services/{MODEL}/revisions/{old[MODEL]}")
    assert serving(cloud) == old and cloud.invariant_holds()


def test_rollback_picks_the_newest_twin_when_a_pair_was_deployed_twice(cloud, runner, ro, tmp_path):
    old = serving(cloud)
    promote_version(cloud, runner, ro, tmp_path, "8")
    labels = dict(cloud.services[WEB]["revisions"][old[WEB]]["labels"])  # version 7's labels, on a later web revision
    cloud.make_revision(WEB, labels, name="brt-web-redeploy")
    ro.rollback(None)
    assert cloud.serving(MODEL) == old[MODEL] and cloud.serving(WEB) == "brt-web-redeploy"
    assert cloud.invariant_holds()


def test_rollback_with_no_record_of_the_previous_revision_says_to_name_one(cloud, ro):
    with pytest.raises(deploy.DeployError, match="pass --to-revision"):
        ro.rollback(None)  # the seeded revision was not made by a no-traffic deploy
    assert cloud.invariant_holds()


def test_rollback_to_a_revision_that_serves_or_does_not_exist_is_an_error(cloud, ro):
    with pytest.raises(deploy.DeployError, match="already serves"):
        ro.rollback(cloud.serving(MODEL))
    with pytest.raises(deploy.DeployError, match="no revision"):
        ro.rollback("brt-model-nowhere")
    assert cloud.invariant_holds()


def test_a_deploy_with_a_repeated_revision_name_is_refused_by_cloud_run(cloud, runner, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(deploy.time, "time", lambda: 2_000_000_000)
    deploy_candidate(cloud, runner, tmp_path)
    args = deploy.parse(["--version", "8", "--no-traffic", "--tag", "candidate", "--keep", str(tmp_path / "m")])
    assert deploy.run(args, runner=runner, session_factory=lambda project: cloud) == 2
    assert "already exists" in capsys.readouterr().err


def test_rollback_to_a_revision_deploy_py_did_not_make_is_an_error(cloud, ro):
    cloud.services[MODEL]["traffic"] = [{"type": cloudrun.TARGET_REVISION, "revision": cloud.serving(MODEL), "percent": 100}]
    cloud.make_revision(MODEL, {}, name="brt-model-by-hand")
    with pytest.raises(deploy.DeployError, match="did not make it"):
        ro.rollback("brt-model-by-hand")


def test_rollback_with_no_matching_web_revision_is_an_error(cloud, runner, ro, tmp_path):
    old = serving(cloud)
    promote_version(cloud, runner, ro, tmp_path, "8")
    cloud.services[WEB]["revisions"].pop(old[WEB])
    with pytest.raises(deploy.DeployError, match="no revision labelled"):
        ro.rollback(None)
    assert cloud.serving_version(MODEL) == "8" and cloud.invariant_holds()


def test_a_rollback_whose_second_move_fails_puts_the_first_back(cloud, runner, ro, tmp_path):
    promote_version(cloud, runner, ro, tmp_path, "8")
    new = serving(cloud)
    cloud.fail_patch(WEB, "traffic")
    with pytest.raises(deploy.DeployError, match="put back"):
        ro.rollback(None)
    assert serving(cloud) == new and cloud.alias == "8" and cloud.invariant_holds()


# ---- the commands, through run()


def test_the_commands_run_end_to_end_through_the_command_line(cloud, runner, tmp_path, expected, request_body, capsys):
    deploy_candidate(cloud, runner, tmp_path)
    expected_file, smoke_file = tmp_path / "expected.json", tmp_path / "smoke.json"
    expected_file.write_text(json.dumps({"predictions": expected}), encoding="utf-8")
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request_body), encoding="utf-8")
    clock = fakes.Clock()

    def go(*argv, transport=None):
        return rollout.run(rollout.parse(list(argv)), runner=runner, session_factory=lambda project: cloud,
                           transport=transport, clock=clock, env={"BRT_ID_TOKEN": fakes.ID_TOKEN})

    assert go("smoke", "--expected", str(expected_file), "--request", str(request_file), "--out", str(smoke_file),
              transport=fakes.Transport(clock, expected, "8")) == 0
    assert json.loads(smoke_file.read_text(encoding="utf-8"))["passed"] is True
    assert go("promote", "--smoke", str(smoke_file)) == 0 and cloud.invariant_holds() and cloud.alias == "8"
    assert go("rollback") == 0 and cloud.alias == "7" and cloud.invariant_holds()
    assert go("rollback") == 2  # the revision serving now records no revision before it
    out = capsys.readouterr()
    assert "all checks passed" in out.out and "rolled back" in out.out and "rollout failed at step rollback" in out.err
    assert fakes.ID_TOKEN not in out.out + out.err


def test_a_failed_smoke_check_exits_1_and_writes_the_record(cloud, runner, tmp_path, expected, request_body):
    deploy_candidate(cloud, runner, tmp_path)
    (tmp_path / "e.json").write_text(json.dumps({"predictions": expected}), encoding="utf-8")
    (tmp_path / "r.json").write_text(json.dumps(request_body), encoding="utf-8")
    clock = fakes.Clock()
    code = rollout.run(rollout.parse(["smoke", "--expected", str(tmp_path / "e.json"), "--request", str(tmp_path / "r.json"),
                                      "--out", str(tmp_path / "s.json"), "--p95-limit-ms", "10"]),
                       runner=runner, session_factory=lambda project: cloud, clock=clock,
                       transport=fakes.Transport(clock, expected, "8"), env={"BRT_ID_TOKEN": fakes.ID_TOKEN})
    assert code == 1
    assert json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["failed_check"].startswith("warm_p95")


def test_the_id_token_comes_from_the_environment_else_from_gcloud(cloud):
    runner = fakes.Runner(cloud)
    assert rollout.id_token({"BRT_ID_TOKEN": "  abc "}, runner) == "abc" and runner.calls == []
    assert rollout.id_token({}, runner) == fakes.ID_TOKEN and runner.calls == [["gcloud", "auth", "print-identity-token"]]
    with pytest.raises(deploy.DeployError, match="no ID token"):
        rollout.id_token({}, fakes.Runner(cloud, gcloud_token=None))


def test_service_names_need_one_model_and_one_web_service(settings):
    names = rollout.service_names(settings)
    assert (names.model, names.web) == (MODEL, WEB)
    broken = deploy.Settings(**{**settings.__dict__, "services": {"a": "model", "b": "model"}})
    with pytest.raises(deploy.DeployError, match="one service"):
        rollout.service_names(broken)


def test_serving_revision_needs_exactly_one_holder_of_100_percent():
    document = {"trafficStatuses": [{"revision": "a", "percent": 60}, {"revision": "b", "percent": 40}]}
    with pytest.raises(deploy.DeployError, match="no single revision"):
        cloudrun.CloudRun.serving_revision(document, "svc")
    assert cloudrun.CloudRun.serving_revision({"trafficStatuses": [{"revision": "p/q/a", "percent": 100}]}, "svc") == "a"


def test_a_registry_that_has_no_alias_holder_reads_as_none(cloud, ro):
    cloud.alias = None
    assert ro.registry.production() is None


# ---- expected.json from the training image


def test_expected_runs_the_recorded_training_image_with_no_network_and_no_credentials(
        cloud, tmp_path, expected, request_body):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "metadata.json").write_bytes(cloud.files["surge-forecast/run-b/def/metadata.json"])
    (model_dir / "model.joblib").write_bytes(b"x")
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request_body), encoding="utf-8")
    runner = fakes.Runner(cloud, scored={"predictions": expected})
    settings = deploy.load_settings()
    record = rollout.expected_scores(settings, lambda project: cloud, runner, model_dir, request_file,
                                     tmp_path / "expected.json", out=lambda *a: None)
    image = f"{settings.training_image}@{fakes.TRAINING_DIGEST}"
    assert record["image"] == image and record["model_run_id"] == fakes.MLFLOW_RUN_ID
    assert json.loads((tmp_path / "expected.json").read_text(encoding="utf-8"))["predictions"] == expected
    (pull,), (run,) = runner.docker("pull"), runner.docker("run")
    assert pull[-1] == image and run[run.index("--network") + 1] == "none" and "--read-only" in run
    mounts = [a for a in run if a.startswith("type=bind")]
    assert all(m.endswith(",readonly") for m in mounts if "target=/out" not in m) and len(mounts) == 5
    assert not any("gha-creds" in a or "GOOGLE_APPLICATION_CREDENTIALS" in a or "credentials" in a for a in run)
    assert fakes.TOKEN not in " ".join(run)
    assert not any(str(deploy.ROOT / "Model-Development") in m for m in mounts)  # nothing of Model-Development


@pytest.mark.parametrize("mutate, message", [
    ("no_digest", "records no training_image_digest"),
    ("pull_fails", "docker pull"),
    ("run_fails", "scoring in"),
    ("wrong_units", "units are not the request's"),
])
def test_expected_failures_are_named(cloud, tmp_path, expected, request_body, mutate, message):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    metadata = json.loads(cloud.files["surge-forecast/run-b/def/metadata.json"])
    if mutate == "no_digest":
        metadata["training_image_digest"] = None
    (model_dir / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request_body), encoding="utf-8")
    scored = {"predictions": list(reversed(expected))} if mutate == "wrong_units" else {"predictions": expected}
    runner = fakes.Runner(cloud, scored=scored, docker_fails=("pull",) if mutate == "pull_fails" else
                          ("run",) if mutate == "run_fails" else ())
    with pytest.raises(deploy.DeployError, match=message):
        rollout.expected_scores(deploy.load_settings(), lambda project: cloud, runner, model_dir, request_file,
                                tmp_path / "expected.json", out=lambda *a: None)
    assert not (tmp_path / "expected.json").exists()


def test_expected_with_an_unreadable_metadata_file_is_named(cloud, tmp_path, request_body):
    with pytest.raises(deploy.DeployError, match="cannot read"):
        rollout.expected_scores(deploy.load_settings(), lambda project: cloud, fakes.Runner(cloud), tmp_path,
                                tmp_path / "r.json", tmp_path / "e.json", out=lambda *a: None)


def test_the_expected_command_runs_through_the_command_line(cloud, tmp_path, expected, request_body, capsys):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "metadata.json").write_bytes(cloud.files["surge-forecast/run-b/def/metadata.json"])
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(request_body), encoding="utf-8")
    runner = fakes.Runner(cloud, scored={"predictions": expected})
    code = rollout.run(rollout.parse(["expected", "--model-dir", str(model_dir), "--request", str(request_file),
                                      "--out", str(tmp_path / "expected.json")]),
                       runner=runner, session_factory=lambda project: cloud)
    assert code == 0 and "probabilities from" in capsys.readouterr().out


# ---- reporting


def make_report(ro, outcome, failed="", smoke_record=None, abort_outcome=""):
    return rollout.build_report(ro, outcome, failed, fakes.COMMIT, "https://example.test/run/1", smoke_record,
                                abort_outcome)


def test_a_pass_report_names_the_version_the_revisions_and_the_timings(cloud, runner, ro, expected, request_body, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    record, _ = smoke(ro, cloud, expected, request_body)
    ro.promote(ok_smoke(cloud))
    report = make_report(ro, "pass", smoke_record=record)
    assert report["version"] == "8" and report["failed_check"] is None and report["traffic"] is None
    text, slack = rollout.summary_markdown(report), rollout.slack_text(report)
    for needed in ("8", "first /predict after the deploy", "warm p95", "50.0 ms", fakes.COMMIT, "health", "web_health"):
        assert needed.lower() in text.lower(), needed
    assert slack.startswith("Serving rollout: new model deployed") and "Version: 8" in slack
    assert record["revisions"][MODEL] in slack


def test_a_fail_report_names_the_check_and_says_the_traffic_is_unchanged(cloud, runner, ro, expected, request_body, tmp_path):
    old = serving(cloud)
    deploy_candidate(cloud, runner, tmp_path)
    record, _ = smoke(ro, cloud, expected, request_body, delta=1e-3)
    report = make_report(ro, "fail", "Smoke test the candidate revisions", record)
    assert report["failed_check"].startswith("predict:")  # the smoke record is more specific than the step name
    assert f"traffic is unchanged: {MODEL} still serves revision {old[MODEL]}" in report["traffic"]
    slack = rollout.slack_text(report)
    assert "Serving rollout: failed" in slack and "Failed check: predict:" in slack and "traffic is unchanged" in slack


def test_a_fail_before_the_smoke_test_finds_the_candidate_from_cloud_run(cloud, runner, ro, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    report = make_report(ro, "fail", "Score the fixture in the model's training image")
    assert report["revisions"][MODEL].startswith("brt-model-v8-")
    assert report["failed_check"] == "Score the fixture in the model's training image"


def test_a_fail_report_says_when_the_traffic_did_move(cloud, runner, ro, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    candidate = cloudrun.CloudRun.candidate(cloud.document(MODEL)).revision
    cloud.services[MODEL]["traffic"] = [{"type": cloudrun.TARGET_REVISION, "revision": candidate, "percent": 100}]
    report = make_report(ro, "fail", "x", {"revisions": {MODEL: candidate}, "version": "8"})
    assert "traffic MOVED" in report["traffic"] and "rollback" in report["traffic"]


def test_a_report_without_cloud_run_still_exists(tmp_path, capsys, cloud):
    log = tmp_path / "log.json"
    code = rollout.run(rollout.parse(["report", "--outcome", "fail", "--failed-check", "Authenticate", "--log-out", str(log),
                                      "--smoke", str(tmp_path / "none.json"), "--commit", fakes.COMMIT]),
                       runner=fakes.Runner(cloud), session_factory=lambda project: 1 / 0, env={})
    assert code == 0
    entry = json.loads(log.read_text(encoding="utf-8"))
    assert entry["outcome"] == "fail" and entry["failed_check"] == "Authenticate" and entry["traffic"] is None
    out = capsys.readouterr().out
    assert "Cloud Run could not be read" in out and "traffic state unknown" in out


def broken_registry_rollout(cloud, settings):
    """A Rollout whose registry CLI exits non-zero: the abort cannot move the alias."""
    api = deploy.Api(cloud, "test")
    return rollout.Rollout(settings, cloudrun.CloudRun(api, settings.project, settings.region),
                           rollout.Registry(settings, api, fakes.Runner(cloud, cli_fails=True)), out=lambda *a: None)


def test_a_smoke_failure_whose_abort_fails_reports_the_disagreement_and_the_failed_abort(
        cloud, runner, ro, settings, expected, request_body, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)  # Set champion moved the alias to 8; brt-model still serves 7
    record, _ = smoke(ro, cloud, expected, request_body, delta=1e-3)
    with pytest.raises(deploy.DeployError, match="registry.py rollback --to 7 failed"):
        broken_registry_rollout(cloud, settings).abort()
    report = make_report(ro, "fail", "Smoke test the candidate revisions", record, abort_outcome="failure")
    assert report["failed_check"].startswith("predict:") and report["failed_check"].endswith("the abort step failed too")
    assert report["registry"] == (f"the registry and serving disagree: production is on 8 but {MODEL} serves 7: "
                                  "run python Serving/scripts/rollout.py abort")
    text, slack = rollout.summary_markdown(report), rollout.slack_text(report)
    assert "abort step failed too" in text and report["registry"] in text
    assert "abort step failed too" in slack and f"Registry: {report['registry']}" in slack
    assert "traffic is unchanged" in report["traffic"]  # Cloud Run is fine; the alias is what is wrong


def test_a_report_with_no_cloud_run_or_registry_access_says_to_abort_once_access_works(tmp_path, capsys, cloud):
    log = tmp_path / "log.json"
    code = rollout.run(rollout.parse(["report", "--outcome", "fail", "--failed-check", "Authenticate to Google Cloud",
                                      "--abort-outcome", "skipped", "--log-out", str(log),
                                      "--smoke", str(tmp_path / "none.json"), "--commit", fakes.COMMIT]),
                       runner=fakes.Runner(cloud), session_factory=lambda project: 1 / 0, env={})
    assert code == 0
    expected_text = "the alias could not be read: run python Serving/scripts/rollout.py abort once access works"
    entry = json.loads(log.read_text(encoding="utf-8"))
    assert entry["registry"] == expected_text and entry["failed_check"] == "Authenticate to Google Cloud"
    out = capsys.readouterr().out
    assert f"| Registry | {expected_text} |" in out and expected_text in out  # the summary, and the Slack text


def test_an_alias_that_cannot_be_read_with_cloud_run_reachable_is_the_same_third_case(cloud, runner, ro, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)

    def unreadable():
        raise deploy.DeployError("registry", "403")
    ro.registry.production = unreadable
    report = make_report(ro, "fail", "Smoke test the candidate revisions")
    assert report["registry"].startswith("the alias could not be read: run python Serving/scripts/rollout.py abort")


def test_a_clean_abort_reports_the_registry_consistent_with_what_serves(cloud, runner, ro, expected, request_body, tmp_path):
    deploy_candidate(cloud, runner, tmp_path)
    record, _ = smoke(ro, cloud, expected, request_body, delta=1e-3)
    ro.abort()
    report = make_report(ro, "fail", "Smoke test the candidate revisions", record, abort_outcome="success")
    assert report["registry"] == f"the registry is consistent: production is on version 7, which is what {MODEL} serves"
    assert "abort step failed" not in report["failed_check"]
    slack = rollout.slack_text(report)
    assert f"Registry: {report['registry']}" in slack and "run python" not in slack
    assert make_report(ro, "pass")["registry"] is None  # a pass says nothing about it


def test_the_report_command_writes_the_summary_the_log_entry_and_posts_to_slack(cloud, runner, ro, expected, request_body,
                                                                                tmp_path, capsys):
    deploy_candidate(cloud, runner, tmp_path)
    record, _ = smoke(ro, cloud, expected, request_body)
    ro.promote(ok_smoke(cloud))
    (tmp_path / "smoke.json").write_text(json.dumps(record), encoding="utf-8")
    summary = tmp_path / "summary.md"
    code = rollout.run(rollout.parse(["report", "--outcome", "pass", "--smoke", str(tmp_path / "smoke.json"),
                                      "--log-out", str(tmp_path / "log.json"), "--commit", fakes.COMMIT,
                                      "--run-url", "https://example.test/run/1"]),
                       runner=runner, session_factory=lambda project: cloud,
                       env={"GITHUB_STEP_SUMMARY": str(summary)})
    assert code == 0
    assert "### Serving rollout" in summary.read_text(encoding="utf-8")
    entry = json.loads((tmp_path / "log.json").read_text(encoding="utf-8"))
    assert entry == {"outcome": "pass", "version": "8", "revisions": record["revisions"], "commit": fakes.COMMIT,
                     "failed_check": None, "traffic": None, "registry": None, "run_url": "https://example.test/run/1"}
    assert "::warning::SLACK_ALERT_WEBHOOK is empty" in capsys.readouterr().out  # no webhook: a warning, exit 0


class Opened:
    def __init__(self, fail=None):
        self.fail, self.requests = fail, []

    def __call__(self, request, timeout):
        self.requests.append(request)
        if self.fail:
            raise self.fail
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b"ok"


def test_slack_is_posted_to_an_https_webhook_and_an_outage_is_a_warning():
    lines = []
    opened = Opened()
    assert rollout.post_slack("hello", {"SLACK_ALERT_WEBHOOK": "https://hooks.example/T/secret"}, lines.append, opened)
    assert json.loads(opened.requests[0].data) == {"text": "hello"} and lines == ["Slack message sent"]
    import urllib.error
    down, lines = Opened(urllib.error.URLError("https://hooks.example/T/secret refused")), []
    assert rollout.post_slack("hello", {"SLACK_ALERT_WEBHOOK": "https://hooks.example/T/secret"}, lines.append, down) is False
    assert lines == ["::warning::Slack post failed (URLError); the rollout result is unchanged"]
    assert "secret" not in "".join(lines)


def test_an_empty_or_non_https_webhook_is_a_warning_not_a_failure():
    lines = []
    assert rollout.post_slack("m", {"SLACK_ALERT_WEBHOOK": "  "}, lines.append) is False
    assert lines[0].startswith("::warning::SLACK_ALERT_WEBHOOK is empty") and lines[1] == "m"
    lines.clear()
    assert rollout.post_slack("m", {"SLACK_ALERT_WEBHOOK": "http://insecure"}, lines.append) is False
    assert "not an https URL" in lines[0]


def test_slack_text_escapes_the_control_characters():
    assert rollout.escape("a & b <c> d") == "a &amp; b &lt;c&gt; d"


def test_the_dispatch_failed_message_carries_the_recovery_command(capsys):
    text = rollout.dispatch_failed_text("12", "https://example.test/run/9")
    assert "Recovery: gh workflow run deploy.yml --ref main -f version=12" in text and "version 12" in text
    unknown = rollout.dispatch_failed_text("unknown", "https://example.test/run/9")
    assert "-f version=&lt;model_version in the run's champion.json&gt;" in unknown
    assert rollout.run(rollout.parse(["dispatch-failed", "--version", "12", "--run-url", "u"]), env={}) == 0
    assert "::warning::SLACK_ALERT_WEBHOOK is empty" in capsys.readouterr().out
