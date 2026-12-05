"""The brief's JSON Schema (docs/contracts/schemas/agent-brief.schema.json, draft 2020-12), as a validator."""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator


class Schema:
    def __init__(self, path: Path):
        schema = json.loads(path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        self.validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)

    def errors(self, document: dict) -> list[str]:
        """One line per way the document breaks the schema, by path; empty when it is valid."""
        found = sorted(self.validator.iter_errors(document), key=lambda error: [str(p) for p in error.absolute_path])
        return [f"{'/'.join(str(p) for p in error.absolute_path) or '(the brief)'}: {error.message}" for error in found]
