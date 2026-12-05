"""The offline eval set (#173, ADR-044 decision 12): each evening of scenarios.py through the prompt, the checks,
the schema and the contract's rules, and each typical mistake caught by its own check and no other."""

import json
import re

import pytest
from conftest import DATA_VERSION, DAY, MODEL_VERSION, SCHEMAS, FakeBucket, FakeGemini, contract_failures, passing_text
from scenarios import EVENINGS, MISTAKES

from agents import checks, inputs
from agents.brief import build
from agents.prompt import SYSTEM, user_prompt
from agents.publish import Request, run
from agents.schema import Schema

SCHEMA = Schema(SCHEMAS / "agent-brief.schema.json")
CASES = [(evening, mistake) for evening in EVENINGS for mistake in MISTAKES if mistake.applies(evening)]


def draft_of(evening, settings):
    return build(inputs.load(FakeBucket(evening.files()), DAY, DATA_VERSION, MODEL_VERSION), settings)


@pytest.mark.parametrize("evening", EVENINGS, ids=[evening.name for evening in EVENINGS])
def test_the_evening_is_what_it_says(evening, settings):
    draft = draft_of(evening, settings)
    assert tuple(row["unit"] for row in draft.flagged) == evening.flagged
    measured = evening.monitoring == "2026-12-03.json"
    assert (draft.unmeasured == ()) is measured
    assert len(draft.units) == 24


@pytest.mark.parametrize("evening", EVENINGS, ids=[evening.name for evening in EVENINGS])
def test_the_prompt_holds_no_digit_outside_a_key(evening, settings):
    prompt = user_prompt(draft_of(evening, settings), [])
    assert not re.search(r"\d", re.sub(r"\{f[0-9]+\}", "", SYSTEM + prompt))


@pytest.mark.parametrize("evening", EVENINGS, ids=[evening.name for evening in EVENINGS])
def test_a_compliant_text_is_published_and_keeps_the_contract(evening, settings):
    bucket = FakeBucket(evening.files())
    outcome = run(Request(DAY, DATA_VERSION, MODEL_VERSION, 1), bucket=bucket, gemini=FakeGemini(passing_text),
                  critic=lambda brief, read: [], settings=settings, schema=SCHEMA, sleep=lambda seconds: None)
    assert (outcome.status, outcome.model_calls) == ("published", 1), outcome.failures
    brief = json.loads(bucket.writes[0][1])
    assert SCHEMA.errors(brief) == [] and contract_failures(brief, bucket.files) == []
    assert [row["unit"] for row in brief["flagged"]] == list(evening.flagged)


def test_every_mistake_is_tried_and_the_near_misses_on_the_nine_flag_evening():
    assert {mistake.name for _, mistake in CASES} == {mistake.name for mistake in MISTAKES}
    nine = [mistake.name for evening, mistake in CASES if evening.name == "nine flags, health measured"]
    assert {"West Roxbury for Roxbury", "South Boston for South Boston Waterfront"} <= set(nine)


@pytest.mark.parametrize("evening,mistake", CASES, ids=[f"{evening.name}: {mistake.name}" for evening, mistake in CASES])
def test_each_typical_mistake_is_caught_by_its_own_check(evening, mistake, settings):
    draft = draft_of(evening, settings)
    good = passing_text(user_prompt(draft, []))
    assert checks.review(good, draft, settings)[1] == []
    found = checks.review(mistake.make(good), draft, settings)[1]
    assert len(found) == len(mistake.expect), found
    for expected in mistake.expect:
        assert any(failure.startswith(expected) for failure in found), (expected, found)
