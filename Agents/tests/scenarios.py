"""The offline eval set (#173, ADR-044 decision 12): five evenings built in memory from the D5 fixtures, and
the mistakes a model typically makes, each with the check that must catch it.

An evening is the fixture bucket with the forecast's threshold rewritten, each row's prediction recomputed
from it as the forecast contract defines it, and a monitoring file chosen. The forecast rows file has all 24
neighborhoods, so any threshold builds a full brief. test_scenarios.py runs every evening through the prompt,
the checks, the schema and the contract's rules with a fake Gemini; part 2's live eval runs the same evenings
through the real one.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable
from dataclasses import dataclass

import pyarrow as pa
import pyarrow.parquet as pq
from conftest import FORECAST, fixture_files, monitoring_file

MONITORING = "monitoring/2026-11-26.json"
THREE = ("Dorchester", "Roxbury", "Mattapan")
NINE = ("Dorchester", "Roxbury", "Mattapan", "Hyde Park", "Mission Hill", "South Boston Waterfront", "West End",
        "South End", "Beacon Hill")


def with_threshold(data: bytes, threshold: float) -> bytes:
    """The forecast file with another threshold, each row's prediction recomputed from it."""
    table = pq.read_table(io.BytesIO(data))
    metadata = table.schema.metadata
    flags = [int(probability >= threshold) for probability in table.column("probability").to_pylist()]
    for name, values in (("threshold", [threshold] * table.num_rows), ("prediction", flags)):
        index = table.schema.get_field_index(name)
        table = table.set_column(index, table.schema.field(name), pa.array(values, table.schema.field(name).type))
    sink = io.BytesIO()
    pq.write_table(table.replace_schema_metadata(metadata), sink)
    return sink.getvalue()


@dataclass(frozen=True)
class Evening:
    name: str
    threshold: float | None  # None keeps the fixture's own, 0.096
    monitoring: str | None  # the monitoring fixture the bucket holds for the day; None before the first
    flagged: tuple[str, ...]  # what the forecast flags, most probable first

    def files(self) -> dict[str, bytes]:
        found = fixture_files()
        if self.threshold is not None:
            found[FORECAST] = with_threshold(found[FORECAST], self.threshold)
        if self.monitoring is not None:
            found[MONITORING] = monitoring_file(self.monitoring)
        return found


EVENINGS = (
    Evening("three flags, health not measured", None, None, THREE),
    Evening("three flags, too few graded", None, "2026-11-27.json", THREE),
    Evening("three flags, health measured", None, "2026-12-03.json", THREE),
    Evening("a quiet evening", 0.2, None, ()),
    # The longest brief: the most facts, near-miss names (South Boston Waterfront and Roxbury are flagged,
    # South Boston and West Roxbury are not) and the example's Hyde Park flagged while its East Boston is not.
    Evening("nine flags, health measured", 0.05, "2026-12-03.json", NINE),
)

OPENING_FAILURE = 'the text must begin with "Advisory forecast for tomorrow, for human review."'


@dataclass(frozen=True)
class Mistake:
    name: str
    make: Callable[[str], str]  # from a compliant text as Gemini writes it, keys in place of numbers
    expect: tuple[str, ...]  # how each failure it must cause begins, and no other
    applies: Callable[[Evening], bool] = lambda evening: True


MISTAKES = (
    Mistake("a preamble", lambda text: "Here is tomorrow's brief.\n\n" + text, (OPENING_FAILURE,)),
    Mistake("a title", lambda text: "Evening Brief\n" + text, (OPENING_FAILURE,)),
    Mistake("markdown", lambda text: text + " **Advisory only.**", ("the text has markup (*)",)),
    Mistake("a list", lambda text: text + "\n- Review it before acting.", ("the text has list lines",)),
    Mistake("a date", lambda text: text + " Issued on November 25.", ("the text writes digits itself (25.)",)),
    Mistake("a cause word", lambda text: text + " Rain drives the requests.", ("the text uses 'drives'",)),
    Mistake("a neighborhood that is not flagged", lambda text: text + " Allston is quiet.",
            ("the text names Allston, which is not flagged",)),
    Mistake("the example's neighborhood", lambda text: text + " East Boston is quiet.",
            ("the text names East Boston, which is not flagged",)),
    Mistake("West Roxbury for Roxbury", lambda text: re.sub(r"(?<!West )\bRoxbury\b", "West Roxbury", text),
            ("the text does not name Roxbury;", "the text names West Roxbury, which is not flagged"),
            lambda evening: "Roxbury" in evening.flagged and "West Roxbury" not in evening.flagged),
    Mistake("South Boston for South Boston Waterfront",
            lambda text: text.replace("South Boston Waterfront", "South Boston"),
            ("the text does not name South Boston Waterfront;", "the text names South Boston, which is not flagged"),
            lambda evening: "South Boston Waterfront" in evening.flagged and "South Boston" not in evening.flagged),
    Mistake("a key left out", lambda text: text.replace("{f1}", "the threshold"), ("the text leaves out {f1} (",)),
)
