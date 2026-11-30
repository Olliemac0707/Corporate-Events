"""Test the bounded second-wave source frame and request policy."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "wave2_acquire_test", ROOT / "tools/corporate_events/repurchase_wave2_acquire.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def selection() -> dict[str, Any]:
    rows = []
    for year in range(2006, 2016):
        for number in (1, 2):
            acc = f"0000000123-{year % 100:02d}-{number:06d}"
            rows.append(
                {
                    "accession": acc,
                    "source_url": f"https://www.sec.gov/Archives/edgar/data/123/{acc}.txt",
                    "filed": f"{year}-03-01",
                    "form": "8-K",
                    "cik_from_historical_index": "123",
                }
            )
    return {"entries": rows}


def test_exact_balanced_twenty_source_plan() -> None:
    policy = json.loads(m.POLICY.read_bytes())
    frame = selection()
    assert len(m.validate(policy, frame)) == 20
    frame["entries"].pop()
    with pytest.raises(ValueError, match="SELECTION_INVALID"):
        m.validate(policy, frame)


def test_policy_never_silently_allows_retries_or_market_data() -> None:
    policy = json.loads(m.POLICY.read_bytes())
    for key in ("automatic_retries", "automatic_resume", "market_data_access"):
        changed = dict(policy)
        changed[key] = True
        with pytest.raises(ValueError, match="POLICY_INVALID"):
            m.validate(changed, selection())


def test_filer_path_mismatch_is_rejected() -> None:
    policy = json.loads(m.POLICY.read_bytes())
    frame = selection()
    frame["entries"][0]["cik_from_historical_index"] = "456"
    with pytest.raises(ValueError, match="SOURCE_IDENTITY_INVALID"):
        m.validate(policy, frame)
