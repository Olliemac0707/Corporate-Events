"""Test source-linked development findings and conservative timing gates."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "older_leads_findings_test", ROOT / "tools/corporate_events/repurchase_older_leads_findings.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def fixture() -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, Any]]:
    quote = "On April 21, 2010 the company announced an approved repurchase of common stock."
    quote_sha = m.sec.sha(quote.encode())
    row = {
        "case_key": "case",
        "accession": "accession",
        "evidence": {"quote": quote, "quote_sha256": quote_sha},
    }
    finding = {
        "case_key": "case",
        "accession": "accession",
        "status": "SOURCE_SCOPE_SUPPORTED_PENDING_QA_AND_TIMING",
        "action": "NEW_AUTHORIZATION",
        "source_stated_announcement_date": "2010-04-21",
        "board_approval_date": None,
        "independent_factual_qa_passed": False,
        "first_public_time_certified": False,
        "research_qualifying": False,
        "evidence": [
            {
                "evidence_id": "e1",
                "quote_sha256": quote_sha,
                "required_phrase": "approved repurchase",
            }
        ],
    }
    source = {"case_key": "case", "accession": "accession", "source_filed": "2010-04-21"}
    return finding, {"e1": row}, source


def test_source_stated_date_can_be_supported_without_certifying_public_time() -> None:
    finding, evidence, source = fixture()
    m.validate_finding(finding, evidence, source)
    assert not finding["first_public_time_certified"] and not finding["research_qualifying"]


@pytest.mark.parametrize("change", ["quote", "hash", "phrase", "identity"])
def test_evidence_tampering_is_rejected(change: str) -> None:
    finding, evidence, source = fixture()
    if change == "quote":
        evidence["e1"]["evidence"]["quote"] += " altered"
    elif change == "hash":
        finding["evidence"][0]["quote_sha256"] = "0" * 64
    elif change == "phrase":
        finding["evidence"][0]["required_phrase"] = "not in the document"
    else:
        evidence["e1"]["accession"] = "other"
    with pytest.raises(ValueError, match="EVIDENCE_MISMATCH"):
        m.validate_finding(finding, evidence, source)


def test_unsupported_stated_or_approval_date_is_not_inferred() -> None:
    finding, evidence, source = fixture()
    finding["source_stated_announcement_date"] = "2010-04-20"
    with pytest.raises(ValueError, match="STATED_DATE_NOT_SUPPORTED"):
        m.validate_finding(finding, evidence, source)
    finding["source_stated_announcement_date"] = "2010-04-21"
    finding["board_approval_date"] = "2010-04-20"
    with pytest.raises(ValueError, match="APPROVAL_DATE_NOT_SUPPORTED"):
        m.validate_finding(finding, evidence, source)


def test_cannot_promote_provisional_case_to_qualifying_event() -> None:
    finding, evidence, source = fixture()
    finding["research_qualifying"] = True
    with pytest.raises(ValueError, match="IDENTITY_OR_GATE_INVALID"):
        m.validate_finding(finding, evidence, source)
