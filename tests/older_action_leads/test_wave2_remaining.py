"""Protect the untouched-source follow-up and the preserved size-cap stop."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "wave2_remaining_test", ROOT / "tools/corporate_events/repurchase_wave2_remaining.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def frame() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows = [{"url": f"https://www.sec.gov/filing-{number}"} for number in range(1, 21)]
    statuses: list[dict[str, Any]] = [
        {"entry_index": i, "attempts": [{"url": rows[i - 1]["url"]}]} for i in range(1, 13)
    ]
    statuses[-1]["attempts"][0].update(status=200, bytes=m.wave.CAP, partial_sha256="a" * 64)
    old = {
        "status": "STOPPED",
        "stop_reason": m.CAP_REASON,
        "validated_sources": 11,
        "reserved_attempts": 12,
        "source_statuses": statuses,
    }
    return rows, old


def test_only_eight_untouched_sources_are_selected() -> None:
    policy = json.loads(m.POLICY.read_bytes())
    rows, old = frame()
    assert m.remaining_entries(policy, rows, old) == rows[12:]
    assert {r["url"] for r in rows[:12]}.isdisjoint({r["url"] for r in rows[12:]})


def test_previous_stop_and_source_identity_must_match() -> None:
    policy = json.loads(m.POLICY.read_bytes())
    rows, old = frame()
    old["source_statuses"][-1]["attempts"][0]["bytes"] = 1
    with pytest.raises(ValueError, match="PRIOR_STOP_INVALID"):
        m.remaining_entries(policy, rows, old)
    rows, old = frame()
    old["source_statuses"][0]["attempts"][0]["url"] = rows[12]["url"]
    with pytest.raises(ValueError, match="PRIOR_IDENTITY_MISMATCH"):
        m.remaining_entries(policy, rows, old)


def test_only_validated_source_or_preserved_size_cap_allows_next_source() -> None:
    assert m.may_continue({"status": "COMPLETED_SOURCE_VALIDATION_ONLY"})
    capped = {
        "status": "STOPPED",
        "stop_reason": m.CAP_REASON,
        "attempts": [{"status": 200, "bytes": m.wave.CAP, "partial_sha256": "a" * 64}],
    }
    assert m.may_continue(capped)
    for change in (
        {"stop_reason": "LEAD_CHUNKED_HTTP_403_STOP"},
        {"attempts": [{"status": 429, "bytes": m.wave.CAP, "partial_sha256": "a" * 64}]},
        {"attempts": [{"status": 200, "bytes": m.wave.CAP, "partial_sha256": None}]},
    ):
        assert not m.may_continue({**capped, **change})


def test_followup_cannot_enable_retries_or_expand_budget() -> None:
    policy = json.loads(m.POLICY.read_bytes())
    rows, old = frame()
    policy["automatic_retries"] = True
    with pytest.raises(ValueError, match="POLICY_INVALID"):
        m.remaining_entries(policy, rows, old)
