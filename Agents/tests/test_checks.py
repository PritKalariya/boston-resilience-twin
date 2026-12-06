"""The agent's checks on Gemini's text, each failing on purpose, and the prompt Gemini is given."""

import re

import pytest
from conftest import DATA_VERSION, DAY, MODEL_VERSION, SCHEMAS, number_token, passing_text, with_settings

from agents import checks, inputs, prompt
from agents.brief import Draft, Fact, build
from agents.prompt import SYSTEM, user_prompt
from agents.schema import Schema

OPENING_FAILURE = 'the text must begin with "Advisory forecast for tomorrow, for human review."'


@pytest.fixture
def draft(bucket, settings):
    return build(inputs.load(bucket, DAY, DATA_VERSION, MODEL_VERSION), settings)


@pytest.fixture
def good(draft):
    return passing_text(user_prompt(draft, []))


def failures(raw, draft, settings):
    return checks.review(raw, draft, settings)[1]


def test_a_text_that_follows_every_rule_passes(draft, settings, good):
    text, problems = checks.review(good, draft, settings)
    assert problems == []
    assert "{" not in text and "}" not in text
    assert all(number_token(claim["display"]).search(text) for claim in draft.claims)
    assert "Dorchester: the probability of a surge in storm-related service requests tomorrow: 0.19." in text


def test_an_unknown_key(draft, settings, good):
    assert any("uses {f99}, which no fact has" in p for p in failures(good + " See {f99}.", draft, settings))


def test_a_key_left_out(draft, settings, good):
    found = failures(good.replace("{f5}", "rain"), draft, settings)
    assert any(p.startswith("the text leaves out {f5} (Dorchester, Roxbury and Mattapan: forecast precipitation")
               for p in found)


def test_a_brace_outside_a_key(draft, settings, good):
    assert any("a brace that is not part of a key" in p for p in failures(good + " {F1}", draft, settings))


@pytest.mark.parametrize("extra", ["On 2026-11-26 the city", "three point 1", "about 19%", "the 311 line"])
def test_a_digit_outside_a_key(draft, settings, good, extra):
    found = failures(f"{good} {extra}.", draft, settings)
    assert any(p.startswith("the text writes digits itself (") for p in found)


@pytest.mark.parametrize("change", [
    lambda good: good.replace("Advisory forecast", "Forecast", 1),
    lambda good: "Here is tomorrow's brief.\n\n" + good,
    lambda good: "Evening brief\n" + good,
])
def test_the_text_must_begin_with_the_opening(draft, settings, good, change):
    found = failures(change(good), draft, settings)
    assert any(p.startswith(OPENING_FAILURE) for p in found), found


@pytest.mark.parametrize("extra,shown", [(" **Read it.**", "(*)"), (" <b>Read it.</b>", "(< >)"),
                                         (" Read # it.", "(#)"), (" Read_it | `now` ~", "(_ ` | ~)")])
def test_markup_is_refused(draft, settings, good, extra, shown):
    assert (f"the text has markup {shown}; write plain text, with no markdown, HTML or symbols"
            in failures(good + extra, draft, settings))


@pytest.mark.parametrize("extra", ["\n- Dorchester is flagged.", "\n  + Dorchester is flagged.",
                                   "\n• Dorchester is flagged."])
def test_list_lines_are_refused(draft, settings, good, extra):
    assert "the text has list lines; write paragraphs, with no list" in failures(good + extra, draft, settings)


def test_a_hyphen_in_a_sentence_is_not_a_list(draft, settings, good):
    assert failures(good + "\nStorm-related requests are - as ever - advisory.", draft, settings) == []


def test_the_text_must_say_not_causes_when_an_input_is_named(draft, settings, good):
    assert any('"not causes"' in p for p in failures(good.replace("not causes", "not proof"), draft, settings))


@pytest.mark.parametrize("sentence,word", [
    ("Dorchester is flagged because of the rain.", "because"),
    ("The surge is due to wind.", "due to"),
    ("Flags are DRIVEN   BY tree requests.", "driven   by"),
    ("Rain leads to more requests.", "leads to"),
    ("As a result, Roxbury is flagged.", "as a result"),
])
def test_cause_words_are_refused(draft, settings, good, sentence, word):
    found = failures(f"{good} {sentence}", draft, settings)
    assert any(f"uses {word!r}" in p for p in found), found


def test_not_causes_alone_is_allowed_and_cause_inside_a_word_is_not_a_cause(draft, settings, good):
    assert failures(good + " Not causes, again. The causeway is open.", draft, settings) == []


def test_every_flagged_neighborhood_is_named(draft, settings, good):
    found = failures(good.replace("Mattapan", "the last one"), draft, settings)
    assert any(p.startswith("the text does not name Mattapan") for p in found)


def test_a_neighborhood_that_is_not_flagged_is_refused(draft, settings, good):
    found = failures(good + " Allston and Back Bay are quiet. Allston again.", draft, settings)
    assert ("the text names Allston, Back Bay, which are not flagged tomorrow; name only the flagged neighborhoods"
            in found)
    found = failures(good + " East Boston is quiet.", draft, settings)  # the example's name, copied
    assert any(p.startswith("the text names East Boston, which is not flagged tomorrow") for p in found)


def test_a_longer_name_does_not_name_a_flagged_neighborhood(draft, settings, good):
    # Roxbury is flagged on the fixture evening and West Roxbury is not: a match on "Roxbury" alone would pass.
    found = failures(re.sub(r"\bRoxbury\b", "West Roxbury", good), draft, settings)
    assert any(p.startswith("the text does not name Roxbury;") for p in found), found
    assert any(p.startswith("the text names West Roxbury, which is not flagged tomorrow") for p in found), found


def test_names_takes_the_longest_name_that_fits():
    units = ("Roxbury", "West Roxbury", "South Boston", "South Boston Waterfront", "Dorchester")
    text = "South Boston Waterfront and West Roxbury, then Roxbury's and South Boston. Dorchester-wide; Dorchesters."
    assert checks.names(text, units) == ["South Boston Waterfront", "West Roxbury", "Roxbury", "South Boston",
                                         "Dorchester"]
    assert checks.names(text, ()) == []


def test_names_reads_a_name_in_any_case_and_spacing():
    units = ("Allston", "Roxbury", "West Roxbury")
    text = "ALLSTON, west roxbury and West\u00a0Roxbury; then Roxbury's and West\n Roxbury."
    assert checks.names(text, units) == ["Allston", "West Roxbury", "West Roxbury", "Roxbury", "West Roxbury"]


def test_the_text_has_a_length_limit(draft, settings, good):
    found = failures(good, draft, with_settings(settings, max_text_chars=100))
    assert any(re.match(r"the text has \d+ characters; keep it under 100", p) for p in found)


@pytest.mark.parametrize("old,new", [("{f2}.", "{f2}{f3}."), ("{f5}.", "{f5}mm.")])
def test_a_number_that_touches_another_number_or_a_word(draft, settings, good, old, new):
    found = failures(good.replace(old, new, 1), draft, settings)
    assert any("touch another number or a word" in p for p in found), found


@pytest.mark.parametrize("display,text,found", [
    ("0.1", "probability 0.14", False), ("1", "gusts of 14.8", False), ("1", "alert count 1.", True),
    ("2.4", "ratio 2.4, then", True), ("4.2", "x4.2", False), ("0.19", "(0.19)", True)])
def test_number_token_is_the_contracts_rule(display, text, found):
    assert bool(checks.number_token(display).search(text)) is found
    assert bool(number_token(display).search(text)) is found


def test_a_quiet_evening_is_told_and_needs_no_not_causes(settings, bucket):
    forecast = inputs.load(bucket, DAY, DATA_VERSION, MODEL_VERSION).forecast
    quiet = inputs.Forecast(**{**forecast.__dict__, "rows": tuple({**row, "prediction": 0} for row in forecast.rows),
                               "threshold": 0.99})
    draft = build(inputs.Inputs(forecast=quiet, rows_uri="", rows={}, monitoring=None), settings)
    quiet_prompt = user_prompt(draft, [])
    assert "No neighborhood is flagged for tomorrow." in quiet_prompt and "Flagged neighborhoods" not in quiet_prompt
    assert quiet_prompt.endswith("Name no neighborhood, since none is flagged.\n</task>")
    text, problems = checks.review("Advisory forecast for tomorrow, for human review. No neighborhood reached the "
                                   "threshold of {f1}. Model health is not measured yet.", draft, settings)
    assert problems == []
    assert Schema(SCHEMAS / "agent-brief.schema.json").errors(draft.document(text)) == []


def without_keys(text: str) -> str:
    return re.sub(r"\{f[0-9]+\}", "", text)


def test_the_prompt_holds_no_digit_outside_a_key(draft, bucket, settings):
    from conftest import monitoring_file

    assert not re.search(r"\d", without_keys(SYSTEM))
    assert not re.search(r"\d", without_keys(user_prompt(draft, [])))
    bucket.files["monitoring/2026-11-26.json"] = monitoring_file("2026-12-03.json")
    rich = build(inputs.load(bucket, DAY, DATA_VERSION, MODEL_VERSION), settings)
    assert not re.search(r"\d", without_keys(user_prompt(rich, [])))


def test_the_instructions_have_their_sections_and_one_example():
    for tag in ("role", "constraints", "output_format", "example", "brief"):
        assert (SYSTEM.count(f"<{tag}>"), SYSTEM.count(f"</{tag}>")) == (1, 1), tag
    assert SYSTEM.index("</role>") < SYSTEM.index("<constraints>") < SYSTEM.index("<output_format>") < SYSTEM.index(
        "<example>")
    assert "- Begin with: Advisory forecast for tomorrow, for human review.\n" in SYSTEM
    assert "- Write only the brief: no preamble, title or notes.\n" in SYSTEM
    assert '"associations, not causes"' in SYSTEM
    assert prompt.EXAMPLE_BRIEF in SYSTEM and prompt.context(prompt.EXAMPLE_FLAGGED, prompt.EXAMPLE_FACTS,
                                                             prompt.EXAMPLE_UNMEASURED) in SYSTEM


def test_the_example_passes_review(draft, settings):
    displays = {"f1": "0.096", "f2": "0.31", "f3": "2.4", "f4": "1", "f5": "21.5", "f6": "0.12"}
    example = Draft(
        forecast_date="2026-11-26", model_version=MODEL_VERSION, data_version=DATA_VERSION,
        flagged=[{"unit": "East Boston", "probability": 0.31, "associations": [{"feature": "tree_rel7", "value": 2.4}]},
                 {"unit": "Hyde Park", "probability": 0.12, "associations": [{"feature": "alert_tree_count", "value": 1}]}],
        model_health={}, claims=[{"id": f"c{n}", "display": shown} for n, shown in enumerate(displays.values(), start=1)],
        facts=tuple(Fact(key, displays[key], label) for key, label in prompt.EXAMPLE_FACTS),
        unmeasured=prompt.EXAMPLE_UNMEASURED, units=draft.units, key_of={})
    text, problems = checks.review(prompt.EXAMPLE_BRIEF, example, settings)
    assert problems == []
    assert text.startswith("Advisory forecast for tomorrow, for human review. East Boston and Hyde Park are flagged")


def test_the_examples_labels_are_the_services(draft, settings):
    # The fixture evening has no monitoring file, as the example has none.
    assert prompt.EXAMPLE_UNMEASURED == draft.unmeasured
    labels = [label.split(": ", 1)[1] for _, label in prompt.EXAMPLE_FACTS[2:5]]
    assert labels == [settings.label(feature).label for feature in ("tree_rel7", "alert_tree_count", "wx_gust_max_ms")]
    assert [fact.label for fact in draft.facts[:2]] == [prompt.EXAMPLE_FACTS[0][1],
                                                        prompt.EXAMPLE_FACTS[1][1].replace("East Boston", "Dorchester")]


def test_the_prompt_puts_the_context_first_and_the_task_last(draft):
    first = user_prompt(draft, [])
    assert first.startswith("<context>\nThe forecast is for tomorrow.\nFlagged neighborhoods, most probable first: "
                            "Dorchester, Roxbury, Mattapan.\n<facts>\n{f1}: the model's threshold")
    assert [line.split(":")[0] for line in first.splitlines() if line.startswith("{f")] == [
        f"{{f{n}}}" for n in range(1, 10)]
    assert ("</facts>\n<unmeasured>\n- model health (F-score, recall and fairness gap): not measured yet, as no "
            "forecast has been graded yet\n</unmeasured>\n</context>\n<task>\n") in first
    assert "<previous_text>" not in first and "<feedback>" not in first
    assert first.endswith('<task>\nBased on the context above, write tomorrow\'s brief. Begin with "Advisory forecast '
                          'for tomorrow, for human review." Use every key at least once, and write no digit yourself. '
                          "Name only the flagged neighborhoods, each exactly as given. Say that the inputs are "
                          "associations, not causes.\n</task>")


def test_a_retry_shows_the_rejected_text_and_asks_for_a_revision(draft):
    retry = user_prompt(draft, ["the text leaves out {f3}", "critic: {f2}: does not match"],
                        previous="  Advisory forecast {f1}, written on 2026-11-26.  \n")
    assert ("</context>\n<previous_text>\nAdvisory forecast {f1}, written on 2026-11-26.\n</previous_text>\n"
            "<feedback>\n- the text leaves out {f3}\n- critic: {f2}: does not match\n</feedback>\n<task>\n"
            "Based on the context above, revise your previous text: fix every point in the feedback and write the "
            "whole brief again. Begin with") in retry
