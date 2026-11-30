"""Replay bounded SEC evidence and validate post-review development findings."""

from __future__ import annotations

import calendar
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repurchase_older_leads_acquire as acquire  # noqa: E402
import repurchase_older_leads_review as review  # noqa: E402
import sec_timing_diagnostics as base  # noqa: E402

sec = acquire.sec
ROOT, PRIVATE, PROTOCOL = acquire.ROOT, acquire.PRIVATE, acquire.PROTOCOL
OUTPUT = PRIVATE / "repurchase-older-leads-findings-v1"
SPEC = PRIVATE / "repurchase-older-leads-findings-spec-v1.json"
POLICY = PROTOCOL / "repurchase-older-leads-findings-policy-v1.json"
REGISTRY = PROTOCOL / "repurchase-older-leads-findings-extension-v1.json"
REGISTERED = {
    "tools/corporate_events/repurchase_older_leads_findings.py",
    "tests/older_action_leads/test_older_leads_findings.py",
    "protocols/corporate-event-alpha-v1/repurchase-older-leads-findings-policy-v1.json",
}


def readable_date(value: str) -> str:
    parsed = date.fromisoformat(value)
    return f"{calendar.month_name[parsed.month]} {parsed.day}, {parsed.year}".casefold()


def validate_finding(
    finding: dict[str, Any], evidence: dict[str, dict[str, Any]], source: dict[str, Any]
) -> None:
    if (
        finding["case_key"] != source["case_key"]
        or finding["accession"] != source["accession"]
        or finding["independent_factual_qa_passed"] is not False
        or finding["first_public_time_certified"] is not False
        or finding["research_qualifying"] is not False
        or not finding["evidence"]
    ):
        raise ValueError("OLDER_FINDINGS_IDENTITY_OR_GATE_INVALID")
    quotes = []
    for citation in finding["evidence"]:
        row = evidence[citation["evidence_id"]]
        proof = row["evidence"]
        quote = proof["quote"]
        if (
            row["accession"] != finding["accession"]
            or row["case_key"] != finding["case_key"]
            or sec.sha(quote.encode("utf-8")) != proof["quote_sha256"]
            or proof["quote_sha256"] != citation["quote_sha256"]
            or citation["required_phrase"].casefold() not in quote.casefold()
        ):
            raise ValueError("OLDER_FINDINGS_EVIDENCE_MISMATCH")
        quotes.append(quote.casefold())
    if finding["status"] == "SOURCE_SCOPE_SUPPORTED_PENDING_QA_AND_TIMING":
        if finding["action"] not in {"NEW_AUTHORIZATION", "AUTHORIZATION_INCREASE"}:
            raise ValueError("OLDER_FINDINGS_ACTION_INVALID")
        stated = finding["source_stated_announcement_date"]
        if not stated or not any(readable_date(stated) in quote for quote in quotes):
            raise ValueError("OLDER_FINDINGS_STATED_DATE_NOT_SUPPORTED")
        if date.fromisoformat(stated) > date.fromisoformat(source["source_filed"]):
            raise ValueError("OLDER_FINDINGS_STATED_DATE_AFTER_SOURCE")
        approved = finding["board_approval_date"]
        if approved and not any(readable_date(approved) in quote for quote in quotes):
            raise ValueError("OLDER_FINDINGS_APPROVAL_DATE_NOT_SUPPORTED")


def preflight() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[str]]:
    manifest, acquisition, dependencies = review.preflight()
    registry = json.loads(REGISTRY.read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("OLDER_FINDINGS_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("OLDER_FINDINGS_REGISTERED_FILE_CHANGED")
    policy = json.loads(POLICY.read_bytes())
    if (
        policy["findings_count"] != 7
        or policy["source_supported_action_groups"] != 4
        or policy["network_requests_allowed"] != 0
        or policy["independent_qa_passed"] is not False
        or policy["first_public_time_certification"] is not False
        or policy["market_data_access_allowed"] is not False
        or policy["licensed_report_access_allowed"] is not False
    ):
        raise ValueError("OLDER_FINDINGS_POLICY_INVALID")
    if sec.file_sha(review.REGISTRY) != policy["review_extension_sha256"]:
        raise ValueError("OLDER_FINDINGS_REVIEW_REGISTRY_CHANGED")
    for name, digest in policy["private_inputs"].items():
        if sec.file_sha(PRIVATE / name) != digest:
            raise ValueError("OLDER_FINDINGS_PRIVATE_INPUT_CHANGED")
    return manifest, acquisition, policy, [*dependencies, *REGISTERED]


def run() -> dict[str, Any]:
    manifest, acquisition, policy, dependencies = preflight()
    acquire.guard(dependencies)
    sys.addaudithook(
        lambda event, args: (
            (_ for _ in ()).throw(RuntimeError("OLDER_FINDINGS_NETWORK_DENIED"))
            if event.startswith(("socket.", "http.client."))
            else None
        )
    )
    old_summary = json.loads((review.OUTPUT / "summary.json").read_bytes())
    saved = json.loads((review.OUTPUT / "passages.json").read_bytes())["passages"]
    replayed_sources, replayed_passages = [], []
    for item in acquisition["sources"]:
        index = item["entry_index"]
        entry = manifest["entries"][index - 1]
        attempt = item["attempts"][0]
        raw = sec.Cache(acquire.OUTPUT / f"source-{index:02}").read(attempt["sha256"])
        source, passages = review.inspect_source(entry, raw)
        replayed_sources.append(source)
        replayed_passages.extend(passages)
    if replayed_sources != old_summary["sources"] or replayed_passages != saved:
        raise ValueError("OLDER_FINDINGS_SOURCE_OR_PASSAGE_REPLAY_MISMATCH")
    evidence = {row["evidence"]["evidence_id"]: row for row in saved}
    if len(evidence) != len(saved):
        raise ValueError("OLDER_FINDINGS_DUPLICATE_EVIDENCE_ID")
    sources = {source["accession"]: source for source in replayed_sources}
    spec = json.loads(SPEC.read_bytes())
    if spec["passages_sha256"] != sec.file_sha(review.OUTPUT / "passages.json"):
        raise ValueError("OLDER_FINDINGS_PASSAGE_BINDING_CHANGED")
    findings = spec["findings"]
    if len(findings) != policy["findings_count"] or len({f["accession"] for f in findings}) != 7:
        raise ValueError("OLDER_FINDINGS_FRAME_INVALID")
    for finding in findings:
        validate_finding(finding, evidence, sources[finding["accession"]])
    supported = [
        finding
        for finding in findings
        if finding["status"] == "SOURCE_SCOPE_SUPPORTED_PENDING_QA_AND_TIMING"
    ]
    if len(supported) != 4 or len({f["case_key"] for f in supported}) != 4:
        raise ValueError("OLDER_FINDINGS_SUPPORTED_FRAME_INVALID")
    actions = [
        json.loads(line)
        for line in (PRIVATE / "repurchase-context-resolution-v1/actions.jsonl")
        .read_bytes()
        .splitlines()
    ]
    existing = {
        a["case_key"]
        for a in actions
        if a["resolution_status"] == "CURRENT_RELEASE_SOURCE_SCOPE_SUPPORTED"
    }
    if len(existing) != 5 or existing & {f["case_key"] for f in supported}:
        raise ValueError("OLDER_FINDINGS_EXISTING_FRAME_CONFLICT")
    result = {
        "version": "repurchase-older-leads-findings-v1",
        "status": "FOUR_ADDITIONAL_SOURCE_SUPPORTED_ACTION_GROUPS_PENDING_QA_AND_TIMING",
        "findings": findings,
        "sources_replayed": len(replayed_sources),
        "passages_replayed": len(replayed_passages),
        "findings_by_status": dict(Counter(f["status"] for f in findings)),
        "additional_source_supported_action_groups": 4,
        "previous_source_supported_action_groups": 5,
        "combined_provisional_action_groups": 9,
        "economic_action_deduplication_independently_certified": False,
        "first_public_times_certified": 0,
        "independent_full_source_reviews": 0,
        "research_qualifying_events_added": 0,
        "new_HTTP_requests": 0,
        "licensed_report_accesses": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
        "firewall_counter_scope": "This SEC-only replay; the separate owner-run pilot is excluded.",
        "owner_pilot_outcome_exposure": "UNKNOWN_SEPARATE_LOCAL_REPORT_ALREADY_GENERATED",
    }
    OUTPUT.mkdir(exist_ok=True)
    base.immutable(OUTPUT / "summary.json", result)
    base.immutable(
        OUTPUT / "receipt.json",
        {
            "summary_sha256": sec.file_sha(OUTPUT / "summary.json"),
            "spec_sha256": sec.file_sha(SPEC),
            "review_receipt_sha256": sec.file_sha(review.OUTPUT / "receipt.json"),
            "registry_sha256": sec.file_sha(REGISTRY),
        },
    )
    return result


if __name__ == "__main__":
    try:
        result = run()
        print(json.dumps({key: value for key, value in result.items() if key != "findings"}))
    except Exception as error:
        print(json.dumps({"status": "OLDER_FINDINGS_STOPPED", "reason": base.safe_reason(error)}))
        raise SystemExit(2) from None
