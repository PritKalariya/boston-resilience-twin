"""The agent's own checks on Gemini's text, before the schema and the critic see it (ADR-044, decision 5).

Gemini writes each number as its fact's key ({f1}); review() puts each fact's display in its place and lists
what is wrong. Each failure goes back to Gemini as feedback with the next call. The checks:

- every key is used, no key that is not a fact's, and no brace outside a key;
- no digit outside a key, so the text holds no number without a claim (the contract's v1 does not ask this;
  the D20 critic may);
- the text begins with OPENING, which calls the forecast advisory, for human review, and leaves no room for a
  preamble or a title;
- plain text: none of MARKUP's characters and no list lines, so Slack and the map can show it as it is;
- when an input is named, the text says the inputs are associations, "not causes" (the contract: the text
  must say so), and it uses none of brief.csv's cause words outside that phrase;
- it names every flagged neighborhood and no other. names() reads the forecast's neighborhoods longest first, in
  any case and with any white space between their words, so "West Roxbury" does not also name Roxbury, nor "South
  Boston Waterfront" South Boston;
- the text is no longer than max_text_chars;
- every claim's display stands as a whole number in the text: the contract's rule 3, with the pattern
  docs/contracts/tests/test_contracts.py uses, so a key written against a digit or a word fails here first.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from agents.brief import Draft
from agents.config import Settings

KEY = re.compile(r"\{(f[0-9]+)\}")
OPENING = "Advisory forecast for tomorrow, for human review."
NOT_CAUSES = re.compile(r"\bnot\s+causes\b", re.IGNORECASE)
# Markdown, HTML and table characters: Slack would format them, and a web page could read them as markup.
MARKUP = re.compile(r"[<>*_~`#|]")
LIST_LINE = re.compile(r"^[ \t]*(?:[-+*•]|[0-9]+[.)])[ \t]", re.MULTILINE)


def number_token(display: str) -> re.Pattern:
    """display as a whole number: not inside a longer number or a word (the contract's rule 3)."""
    return re.compile(r"(?<![\w.])" + re.escape(display) + r"(?!\w|\.\d)")


def cause_pattern(words: tuple[str, ...]) -> re.Pattern:
    phrases = sorted((r"\s+".join(re.escape(part) for part in word.split()) for word in words), key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(phrases) + r")\b", re.IGNORECASE)


def names(text: str, units: Iterable[str]) -> list[str]:
    """The neighborhoods the text names, in order, each as the forecast writes it. A name matches in any case and
    with any white space between its words ("ALLSTON", or "West Roxbury" with a no-break space), and each match takes
    the longest name that fits, so "West Roxbury" names West Roxbury only."""
    longest_first = sorted({unit for unit in units if unit.strip()}, key=lambda unit: (-len(unit), unit))
    if not longest_first:
        return []
    pattern = re.compile(r"(?<!\w)(?:" + "|".join("(" + r"\s+".join(map(re.escape, unit.split())) + ")"
                                                   for unit in longest_first) + r")(?!\w)", re.IGNORECASE)
    return [longest_first[match.lastindex - 1] for match in pattern.finditer(text)]


def review(raw: str, draft: Draft, settings: Settings) -> tuple[str, list[str]]:
    """The text with every key replaced by its number, and what is wrong with it (empty when nothing is)."""
    facts = {fact.key: fact for fact in draft.facts}
    raw = raw.strip()
    failures = []
    used = set(KEY.findall(raw))
    unknown = sorted(used - set(facts), key=lambda key: int(key[1:]))
    if unknown:
        failures.append(f"the text uses {', '.join('{' + key + '}' for key in unknown)}, which no fact has; "
                        "use only the keys listed")
    left_out = [fact for fact in draft.facts if fact.key not in used]
    if left_out:
        failures.append("the text leaves out " + "; ".join(f"{{{fact.key}}} ({fact.label})" for fact in left_out)
                        + "; use every key at least once")
    bare = KEY.sub(" ", raw)
    if "{" in bare or "}" in bare:
        failures.append("the text has a brace that is not part of a key; write each key exactly as given, like {f1}")
    stray = re.findall(r"\S*\d\S*", bare)
    if stray:
        failures.append(f"the text writes digits itself ({', '.join(stray[:5])}); write every number as its key, "
                        "and no other digit, not even in a date")
    text = KEY.sub(lambda match: facts[match.group(1)].display if match.group(1) in facts else match.group(0), raw)
    if not text.startswith(OPENING):
        failures.append(f'the text must begin with "{OPENING}", with nothing before it: no preamble or title')
    markup = sorted(set(MARKUP.findall(text)))
    if markup:
        failures.append(f"the text has markup ({' '.join(markup)}); write plain text, with no markdown, HTML or "
                        "symbols")
    if LIST_LINE.search(text):
        failures.append("the text has list lines; write paragraphs, with no list")
    if any(row["associations"] for row in draft.flagged) and not NOT_CAUSES.search(text):
        failures.append('the text must say the inputs are associations, "not causes"')
    causal = sorted({match.group(0).lower() for match in cause_pattern(settings.cause_words).finditer(
        NOT_CAUSES.sub(" ", text))})
    if causal:
        failures.append(f"the text uses {', '.join(repr(word) for word in causal)}, which states a cause; "
                        "say the input is associated with the flag instead")
    named = names(text, draft.units)
    flagged = [row["unit"] for row in draft.flagged]
    unnamed = [unit for unit in flagged if unit not in named]
    if unnamed:
        failures.append(f"the text does not name {', '.join(unnamed)}; name every flagged neighborhood exactly "
                        "as given")
    others = list(dict.fromkeys(unit for unit in named if unit not in flagged))
    if others:
        failures.append(f"the text names {', '.join(others)}, which {'is' if len(others) == 1 else 'are'} not "
                        "flagged tomorrow; name only the flagged neighborhoods")
    if len(text) > settings.max_text_chars:
        failures.append(f"the text has {len(text)} characters; keep it under {settings.max_text_chars}")
    if not failures:  # only a text with every key in place can be checked for whole numbers
        touching = sorted({claim["display"] for claim in draft.claims if not number_token(claim["display"]).search(text)})
        if touching:
            failures.append(f"the numbers {', '.join(touching)} touch another number or a word; "
                            "put a space or punctuation on both sides of each key")
    return text, failures
