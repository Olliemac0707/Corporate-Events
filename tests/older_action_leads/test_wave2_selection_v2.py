"""Test repeatable, bounded candidate selection without network or market data."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "wave2_selection_v2_test", ROOT / "tools/corporate_events/repurchase_wave2_selection_v2.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def row(year: int, number: int, cik: str = "123") -> dict[str, Any]:
    acc = f"0000000123-{year % 100:02d}-{number:06d}"
    return {
        "accession": acc,
        "index_filename": f"edgar/data/{cik}/{acc}.txt",
        "cik_from_historical_index": cik,
        "filed": f"{year}-03-01",
        "form": "8-K",
        "source_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}.txt",
    }


def frame() -> dict[str, list[dict[str, Any]]]:
    return {
        item["accession"]: [item]
        for year in m.YEARS
        for number in range(1, 4)
        for item in [row(year, number)]
    }


def test_selection_is_stable_across_input_order_and_balanced_by_year() -> None:
    data = frame()
    selected = m.choose(data, set())
    assert len(selected) == 20
    assert all(
        sum(item["filed"].startswith(str(year)) for item in selected) == 2 for year in m.YEARS
    )
    assert selected == m.choose(dict(reversed(list(data.items()))), set())


def test_previously_seen_and_ambiguous_accessions_are_excluded() -> None:
    data = frame()
    excluded = {row(2006, 1)["accession"]}
    ambiguous = row(2007, 1)
    data[ambiguous["accession"]].append(row(2007, 1, cik="456"))
    result = m.choose(data, excluded)
    accessions = {item["accession"] for item in result}
    assert excluded.isdisjoint(accessions)
    assert ambiguous["accession"] not in accessions


def test_insufficient_year_fails_instead_of_borrowing_another_year() -> None:
    data = frame()
    excluded = {row(2006, 1)["accession"], row(2006, 2)["accession"]}
    with pytest.raises(ValueError, match="INSUFFICIENT_RECONCILED_CANDIDATES"):
        m.choose(data, excluded)


def test_conflicting_duplicate_index_records_fail_closed() -> None:
    data = frame()
    item = row(2006, 1)
    data[item["accession"]].append({**item, "extra": "conflict"})
    with pytest.raises(ValueError, match="CONFLICTING_INDEX_RECORD"):
        m.choose(data, set())


def test_prior_accession_exclusions_include_development_filing_urls() -> None:
    inputs = {
        "initial": {"entries": [{"accession": row(2006, 1)["accession"]}]},
        "older": {"entries": [{"accession": row(2007, 1)["accession"]}]},
        "api": {"entries": [{"accession": row(2008, 1)["accession"]}]},
        "prior": {"entries": [{"accession": row(2009, 1)["accession"]}]},
        "development": {
            "objects": [{"url": row(2010, 1)["source_url"]}, {"url": "https://www.sec.gov/help"}]
        },
    }
    excluded = m.prior_accessions(inputs)
    assert len(excluded) == 5 and row(2010, 1)["accession"] in excluded


def test_audited_legacy_month_requires_complete_unique_records_and_page_hashes() -> None:
    partition: dict[str, Any] = {
        "year": 2006,
        "month": 1,
        "complete": True,
        "document_hits": 2,
        "records": [{"search_hit_id": "one"}, {"search_hit_id": "two"}],
        "raw_page_sha256": ["a" * 64],
    }
    m.validate_partition(partition, 2006, 1, {"2006-01.json", "2006-02.json"})
    partition["records"][1]["search_hit_id"] = "one"
    with pytest.raises(ValueError, match="SEARCH_MONTH_INCOMPLETE"):
        m.validate_partition(partition, 2006, 1, {"2006-01.json"})
    partition["records"][1]["search_hit_id"] = "two"
    partition["raw_page_sha256"] = []
    with pytest.raises(ValueError, match="LEGACY_MONTH_PROOF_INVALID"):
        m.validate_partition(partition, 2006, 1, {"2006-01.json"})


def test_nonlegacy_month_still_requires_explicit_coverage_flag() -> None:
    partition: dict[str, Any] = {
        "year": 2006,
        "month": 3,
        "complete": True,
        "document_hits": 1,
        "records": [{"search_hit_id": "one"}],
    }
    with pytest.raises(ValueError, match="SEARCH_MONTH_INCOMPLETE"):
        m.validate_partition(partition, 2006, 3, {"2006-01.json", "2006-02.json"})
    partition["unique_coverage_equals_exact_total"] = True
    m.validate_partition(partition, 2006, 3, {"2006-01.json", "2006-02.json"})
