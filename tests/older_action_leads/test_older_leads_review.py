"""Exercise source replay and evidence retention with synthetic SEC containers."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "older_leads_review_test", ROOT / "tools/corporate_events/repurchase_older_leads_review.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def entry() -> dict[str, Any]:
    accession = "0000000123-10-000001"
    return {
        "case_key": "synthetic",
        "url": "https://www.sec.gov/Archives/edgar/data/123/" + accession + ".txt",
        "accession": accession,
        "filed": "2010-04-21",
        "form": "8-K",
        "index_filer_cik": "123",
    }


def submission(text: str, extra: str = "") -> bytes:
    return (
        "<SEC-DOCUMENT>synthetic\n<SEC-HEADER>\nACCESSION NUMBER: 0000000123-10-000001\n"
        "CONFORMED SUBMISSION TYPE: 8-K\nFILED AS OF DATE: 20100421\n"
        "CENTRAL INDEX KEY: 123\n</SEC-HEADER>\n<DOCUMENT>\n<TYPE>8-K\n"
        "<SEQUENCE>1\n<FILENAME>main.htm\n<TEXT>\n<html><body><p>"
        + text
        + "</p></body></html>\n</TEXT>\n</DOCUMENT>\n"
        + extra
        + "</SEC-DOCUMENT>\n"
    ).encode()


def test_source_passage_retains_hashes_offsets_and_unresolved_timing() -> None:
    raw = submission("The board authorized a repurchase of common shares.")
    source, rows = m.inspect_source(entry(), raw)
    assert source["container_sha256"] == m.sec.sha(raw)
    assert len(rows) == 1 and rows[0]["accession"] == entry()["accession"]
    evidence = rows[0]["evidence"]
    assert evidence["quote_sha256"] == m.sec.sha(evidence["quote"].encode())
    assert evidence["container_byte_start"] < evidence["container_byte_end"] <= len(raw)
    assert not source["first_public_time_certified"]
    assert not source["independent_factual_qa_passed"]
    assert not source["absence_of_other_disclosure_proven"]


def test_nontext_components_are_retained_without_claiming_review() -> None:
    graphic = (
        "<DOCUMENT>\n<TYPE>GRAPHIC\n<SEQUENCE>2\n<FILENAME>image.jpg\n"
        "<TEXT>\nrepurchase\n</TEXT>\n</DOCUMENT>\n"
    )
    source, rows = m.inspect_source(entry(), submission("No target wording.", graphic))
    assert rows == []
    assert [item["render_status"] for item in source["components"]] == [
        "VISIBLE_TEXT_EXTRACTED",
        "NON_TEXT_COMPONENT_RETAINED",
    ]
    assert not source["absence_of_other_disclosure_proven"]


def test_wrong_source_accession_is_rejected() -> None:
    source = entry()
    source["accession"] = "0000000123-10-000002"
    source["url"] = source["url"].replace("000001.txt", "000002.txt")
    with pytest.raises(ValueError, match="HEADER_MISMATCH_ACCESSION"):
        m.inspect_source(source, submission("A repurchase was authorized."))


def test_replay_is_deterministic() -> None:
    raw = submission("The board authorized a repurchase of common shares.")
    assert m.inspect_source(entry(), raw) == m.inspect_source(entry(), raw)
