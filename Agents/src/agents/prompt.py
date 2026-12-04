"""What Gemini is asked (#173, ADR-044 decision 5): a sectioned system instruction with one worked example,
then the evening's context and, at the very end, the task.

The layout follows Google's prompting guidance for Gemini 3: the role, the constraints and the output format
in the system instruction; one delimiter style throughout (tags such as <context>); the context first and
the task last, after the anchor phrase "Based on the context above"; one example in the same format as the
real context. Gemini 3 thinks before it answers, so the prompt asks for no reasoning in the text.

Gemini sees each fact's key and a plain label, never the number itself, so it has no number to copy, round
or misplace: code puts each display in place of its key (checks.review). The first prompt has no digit
outside a key (the labels are checked in config.read_labels, the rest in the tests). A retry quotes the
rejected text as Gemini wrote it, with what to fix, and asks for a revision of it.

The example has two real neighborhoods, East Boston and Hyde Park, with facts of its own. A text that copies
one of them on an evening when it is not flagged fails checks.review, which names it.
"""

from __future__ import annotations

from collections.abc import Sequence

from agents.brief import PROBABILITY_LABEL, THRESHOLD_LABEL, Draft
from agents.checks import OPENING


def context(flagged: Sequence[str], facts: Sequence[tuple[str, str]], unmeasured: Sequence[str]) -> str:
    """The <context> block: the flagged neighborhoods, each fact as its key and label, and the model health
    measures without a value."""
    lines = ["<context>", "The forecast is for tomorrow."]
    if flagged:
        lines.append(f"Flagged neighborhoods, most probable first: {', '.join(flagged)}.")
    else:
        lines.append("No neighborhood is flagged for tomorrow.")
    lines += ["<facts>", *(f"{{{key}}}: {label}" for key, label in facts), "</facts>"]
    if unmeasured:
        lines += ["<unmeasured>", *(f"- {note}" for note in unmeasured), "</unmeasured>"]
    lines.append("</context>")
    return "\n".join(lines)


# The worked example: its own context and the brief written from it. test_checks.py checks that the brief
# passes checks.review and that its labels are the ones the service writes.
EXAMPLE_FLAGGED = ("East Boston", "Hyde Park")
EXAMPLE_FACTS = (
    ("f1", THRESHOLD_LABEL),
    ("f2", f"East Boston: {PROBABILITY_LABEL}"),
    ("f3", "East Boston: tree requests over the week up to yesterday as a multiple of the neighborhood's usual "
           "level"),
    ("f4", "East Boston and Hyde Park: National Weather Service wind, thunderstorm and tropical storm alerts in "
           "effect tomorrow"),
    ("f5", "East Boston and Hyde Park: forecast strongest wind gust tomorrow in meters per second"),
    ("f6", f"Hyde Park: {PROBABILITY_LABEL}"),
)
EXAMPLE_UNMEASURED = ("model health (F-score, recall and fairness gap): not measured yet, as no forecast has "
                      "been graded yet",)
EXAMPLE_BRIEF = (
    f"{OPENING} East Boston and Hyde Park are flagged for a surge in storm-related service requests tomorrow: "
    "East Boston with a probability of {f2} and Hyde Park with {f6}, against the model's threshold of {f1}.\n\n"
    "In East Boston, tree requests over the week up to yesterday were {f3} times the neighborhood's usual level. "
    "For both neighborhoods, the count of National Weather Service wind, thunderstorm and tropical storm alerts "
    "in effect tomorrow is {f4}, and the forecast strongest wind gust is {f5} meters per second. These inputs are "
    "associated with the flags; they are associations, not causes.\n\n"
    "Model health is not measured yet, as no forecast has been graded yet."
)

SYSTEM = "\n\n".join([
    "<role>\n"
    "You write the evening brief for the City of Boston staff member who reviews a forecast of surges in "
    "storm-related city service requests, neighborhood by neighborhood, for tomorrow. The forecast is advisory: "
    "a person reviews it before anyone acts on it.\n"
    "</role>",

    "<constraints>\n"
    "Code checks every rule below before the brief is published, and a text that breaks one is rejected.\n"
    "- The context gives the flagged neighborhoods, the facts, and the model health measures without a value. "
    "Each fact is a key, such as {f1}, and what its number is; you never see the number.\n"
    "- Write a number only by writing its key, exactly as given, braces included, with a space or punctuation "
    "on both sides. Write no digit yourself anywhere: no dates, years, counts or numbered items. Do not write "
    "numbers out in words either, and add no percent signs or units to a key beyond the unit its fact names.\n"
    "- Use every key at least once. A fact that names several neighborhoods has one value for all of them: "
    "state it once for the group.\n"
    "- Name every flagged neighborhood exactly as given, most probable first, and name no other neighborhood. "
    "When no neighborhood is flagged, say so and name none.\n"
    "- The inputs listed for a neighborhood go with its flag; they are associations, not causes. Say so with "
    'the words "associations, not causes", and describe each input as associated with the flag. Never say that '
    "an input causes, drives, explains or leads to a flag, and do not use the words because, cause, due to, "
    "driven by, leads to, results in or as a result.\n"
    "- Say nothing that is not in the facts: no advice, no actions, nothing about how the model works.\n"
    "- For model health, say what each measure shows. For a measure without a value, say in words that it is "
    "not measured yet and why.\n"
    "</constraints>",

    "<output_format>\n"
    f"- Begin with: {OPENING}\n"
    "- Plain text in two or three short paragraphs, with no headings, lists, markdown or HTML: no asterisks, "
    "underscores, tildes, backticks, pound signs, vertical bars or angle brackets.\n"
    "- Write only the brief: no preamble, title or notes.\n"
    "</output_format>",

    "<example>\n"
    "This example shows one brief written from its own context. Its neighborhoods and facts are not "
    "tomorrow's: write tomorrow's brief only from the context you are given.\n"
    + context(EXAMPLE_FLAGGED, EXAMPLE_FACTS, EXAMPLE_UNMEASURED)
    + "\n<brief>\n" + EXAMPLE_BRIEF + "\n</brief>\n"
    "</example>",
])


def task(draft: Draft, revise: bool) -> str:
    """The instruction at the end of the prompt, with the evening's hard rules restated."""
    opening = ("Based on the context above, revise your previous text: fix every point in the feedback and write "
               "the whole brief again." if revise else "Based on the context above, write tomorrow's brief.")
    rules = [f'Begin with "{OPENING}"', "Use every key at least once, and write no digit yourself."]
    if draft.flagged:
        rules.append("Name only the flagged neighborhoods, each exactly as given.")
    else:
        rules.append("Name no neighborhood, since none is flagged.")
    if any(row["associations"] for row in draft.flagged):
        rules.append("Say that the inputs are associations, not causes.")
    return " ".join([opening, *rules])


def user_prompt(draft: Draft, feedback: Sequence[str], previous: str | None = None) -> str:
    """The evening's prompt. previous is Gemini's last rejected text, as it wrote it, and feedback the reasons
    it was rejected; with previous, the task asks for a revision of it."""
    parts = [context([row["unit"] for row in draft.flagged], [(fact.key, fact.label) for fact in draft.facts],
                     draft.unmeasured)]
    if previous is not None:
        parts += ["<previous_text>", previous.strip(), "</previous_text>"]
    if feedback:
        parts += ["<feedback>", *(f"- {problem}" for problem in feedback), "</feedback>"]
    parts += ["<task>", task(draft, revise=previous is not None), "</task>"]
    return "\n".join(parts)
