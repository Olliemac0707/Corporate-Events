"""Protect the exact two-source follow-up frame and request limits."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "api_march_followup_test", ROOT / "tools/corporate_events/repurchase_api_march_followup.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def source(number: int, filed: str, keyword: bool = False) -> dict[str, Any]:
    accession = f"0000000123-10-{number:06d}"
    return {
        "filing_path": "edgar/data/123/" + accession + ".txt",
        "accession": accession,
        "filed": filed,
        "form": "8-K",
        "cached_keyword_search_hit": keyword,
    }


def test_only_unmatched_march_filings_for_the_target_action_are_selected() -> None:
    data = {
        "cases": [
            {
                "case_key": m.CASE,
                "index_filer_cik": "123",
                "candidates": [
                    source(2, "2010-03-22"),
                    source(1, "2010-03-02"),
                    source(3, "2010-04-01"),
                    source(4, "2010-03-12", keyword=True),
                ],
            },
            {
                "case_key": "other",
                "index_filer_cik": "123",
                "candidates": [source(5, "2010-03-01")],
            },
        ]
    }
    rows = m.select(data)
    assert [row["filed"] for row in rows] == ["2010-03-02", "2010-03-22"]
    policy = json.loads(m.POLICY.read_bytes())
    m.validate(policy, {"entries": rows}, data)
    with pytest.raises(ValueError, match="SELECTION_CHANGED"):
        m.validate(policy, {"entries": rows[:1]}, data)
    policy["automatic_retries"] = True
    with pytest.raises(ValueError, match="POLICY_INVALID"):
        m.validate(policy, {"entries": rows}, data)


def test_duplicate_or_non_sec_source_is_rejected() -> None:
    row = source(1, "2010-03-02")
    data = {"cases": [{"case_key": m.CASE, "index_filer_cik": "123", "candidates": [row, row]}]}
    rows = m.select(data)
    policy = json.loads(m.POLICY.read_bytes())
    with pytest.raises(ValueError, match="SELECTION_CHANGED"):
        m.validate(policy, {"entries": rows}, data)
