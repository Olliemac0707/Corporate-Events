"""Test bounded source-lead selection without network access or market data."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "older_action_leads_test", ROOT / "tools/corporate_events/repurchase_older_action_leads.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def action(**facts: Any) -> dict[str, Any]:
    return {
        "case_key": "case",
        "accession": "0000000123-10-000099",
        "reporting_filer_cik": "000123",
        "source_filed": "2010-05-10",
        "resolution_status": "OLDER_AUTHORIZATION_ORIGINAL_DISCLOSURE_UNRESOLVED",
        "facts": facts,
    }


def index(accession: str, filed: str, cik: str = "123", form: str = "8-K") -> dict[str, Any]:
    return {
        "cik": cik,
        "company": "Example",
        "form": form,
        "filed": filed,
        "filename": "edgar/data/123/" + accession + ".txt",
        "index_source_sha256": "a" * 64,
    }


def hit(accession: str, filed: str, ciks: list[str]) -> dict[str, Any]:
    return {
        "accession": accession,
        "filed": filed,
        "root_forms": ["8-K"],
        "search_ciks": ciks,
        "search_hit_id": accession + ":example",
    }


def test_registered_window_and_network_limits_cannot_silently_change() -> None:
    policy = json.loads(m.POLICY.read_bytes())
    m.validate_policy(policy)
    policy["window"]["days_after_anchor_end"] = 31
    with pytest.raises(ValueError, match="POLICY_SCOPE_INVALID"):
        m.validate_policy(policy)


def test_exact_announcement_anchor_takes_precedence_and_filing_date_caps_window() -> None:
    target = m.target_for(action(stated_announcement_date="2010-04-20", approval_date="2010-04-01"))
    assert target["anchor_kind"] == "stated_announcement_date"
    assert target["window_start"] == "2010-04-13"
    assert target["window_end"] == "2010-05-10"
    assert not target["first_public_time_certified"]


def test_month_anchor_covers_whole_month_and_next_30_days() -> None:
    row = action(approval_month="2010-03")
    target = m.target_for(row)
    assert target["anchor_start"] == "2010-03-01" and target["anchor_end"] == "2010-03-31"
    assert target["window_start"] == "2010-02-22" and target["window_end"] == "2010-04-30"
    assert m.needed_months([target]) == ["2010-02", "2010-03", "2010-04"]


def test_partial_date_never_gets_an_invented_year() -> None:
    target = m.target_for(action(approval_date_as_stated="June 15"))
    assert target["search_status"] == "ANCHOR_YEAR_OR_DATE_UNRESOLVED"
    assert m.needed_months([target]) == []
    selected = m.select(target, [], [])
    assert not selected["candidates"] and not selected["absence_of_other_disclosure_proven"]


@pytest.mark.parametrize("value", ["2010-2-01", "2010-02-31", "2010", 20090201])
def test_malformed_anchors_fail_closed(value: Any) -> None:
    with pytest.raises(ValueError, match="INVALID_ANCHOR"):
        m.target_for(action(approval_date=value))


def test_future_anchor_cannot_be_relabelled_as_prior_evidence() -> None:
    with pytest.raises(ValueError, match="ANCHOR_AFTER_SOURCE"):
        m.target_for(action(approval_date="2010-05-11"))


def test_search_requires_exact_cik_date_accession_and_does_not_certify() -> None:
    target = m.target_for(action(stated_announcement_date="2010-04-20"))
    first, second = "0000000123-10-000001", "0000000123-10-000002"
    sources = [
        index(first, "2010-04-21"),
        index(first, "2010-04-21"),
        index(second, "2010-04-22"),
        index("0000000123-10-000099", "2010-04-23"),
        index("0000000123-10-000003", "2010-04-21", cik="999"),
        index("0000000123-10-000004", "2010-04-21", form="10-Q"),
        index("0000000123-10-000005", "2010-04-12"),
    ]
    search = [
        hit(second, "2010-04-22", ["000123"]),
        hit(first, "2010-04-22", ["123"]),
        hit(first, "2010-04-21", ["999"]),
    ]
    result = m.select(target, sources, search)
    assert [item["accession"] for item in result["candidates"]] == [second, first]
    assert result["metadata_candidate_count"] == 2 and result["keyword_matched_count"] == 1
    assert not result["absence_of_other_disclosure_proven"]
    assert all(not item["source_contents_reviewed"] for item in result["candidates"])
    assert all(not item["first_public_time_certified"] for item in result["candidates"])


def test_missing_search_hit_is_not_interpreted_as_a_negative_event() -> None:
    target = m.target_for(action(approval_date="2010-04-20"))
    result = m.select(target, [index("0000000123-10-000001", "2010-04-21")], [])
    assert not result["candidates"][0]["cached_keyword_search_hit"]
    assert not result["absence_of_other_disclosure_proven"]


def test_explicit_eight_k_search_form_allows_empty_root_form_list() -> None:
    target = m.target_for(action(approval_date="2010-04-20"))
    acc = "0000000123-10-000001"
    record = {**hit(acc, "2010-04-21", ["123"]), "root_forms": [], "search_form": "8-K"}
    result = m.select(target, [index(acc, "2010-04-21")], [record])
    assert result["candidates"][0]["cached_keyword_search_hit"]


def test_conflicting_index_records_fail_closed() -> None:
    target = m.target_for(action(approval_date="2010-04-20"))
    acc = "0000000123-10-000001"
    with pytest.raises(ValueError, match="CONFLICTING_INDEX_METADATA"):
        m.select(target, [index(acc, "2010-04-21"), index(acc, "2010-04-22")], [])


@pytest.mark.parametrize("value", ["", "0", "12x", "１２３", -1, None])
def test_cik_must_be_a_positive_ascii_integer(value: Any) -> None:
    with pytest.raises(ValueError, match="INVALID_CIK"):
        m.cik_number(value)


def test_runtime_firewall_denies_network_and_the_private_pilot_report() -> None:
    script = """
import socket, sys
sys.path.insert(0, sys.argv[1])
import repurchase_older_action_leads as m
m.guard()
try:
    socket.getaddrinfo('example.com', 443)
except Exception as error:
    assert str(error) in {'NETWORK_OUTSIDE_SEC_TRANSPORT_DENIED', 'OLDER_LEADS_NETWORK_DENIED'}
else:
    raise AssertionError('Network was allowed')
try:
    (m.PILOT / 'should-not-be-opened').read_bytes()
except Exception as error:
    assert str(error) == 'OLDER_LEADS_LICENSED_REPORT_ACCESS_DENIED'
else:
    raise AssertionError('Private pilot access was allowed')
print('GUARD_PASS')
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(ROOT / "tools/corporate_events")],
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "GUARD_PASS"
