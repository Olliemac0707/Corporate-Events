"""Check two fixed SEC filings near an unresolved March 2010 announcement."""

from __future__ import annotations

import argparse
import json
import ssl
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repurchase_older_action_leads as leads  # noqa: E402
import repurchase_older_leads_acquire as acquire  # noqa: E402
import repurchase_older_leads_review as review  # noqa: E402
import sec_document_client as documents  # noqa: E402
import sec_timing_diagnostics as base  # noqa: E402

sec = acquire.sec
ROOT, PRIVATE, PROTOCOL = acquire.ROOT, acquire.PRIVATE, acquire.PROTOCOL
OUTPUT = PRIVATE / "repurchase-api-march-followup-v1"
SOURCE = PRIVATE / "repurchase-api-march-source-manifest-v1.json"
POLICY = PROTOCOL / "repurchase-api-march-followup-policy-v1.json"
REGISTRY = PROTOCOL / "repurchase-api-march-followup-extension-v1.json"
REGISTERED = {
    "tools/corporate_events/repurchase_api_march_followup.py",
    "tests/older_action_leads/test_api_march_followup.py",
    "protocols/corporate-event-alpha-v1/repurchase-api-march-followup-policy-v1.json",
}
CASE = "API_2010_03_ANNOUNCEMENT"


def select(summary: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for case in summary["cases"]:
        if case["case_key"] != CASE:
            continue
        for item in case["candidates"]:
            if item["cached_keyword_search_hit"] or not item["filed"].startswith("2010-03-"):
                continue
            rows.append(
                {
                    "case_key": CASE,
                    "url": "https://www.sec.gov/Archives/" + item["filing_path"],
                    "accession": item["accession"],
                    "filed": item["filed"],
                    "form": item["form"],
                    "index_filer_cik": case["index_filer_cik"],
                }
            )
    return sorted(rows, key=lambda row: (row["filed"], row["accession"]))


def validate(policy: dict[str, Any], manifest: dict[str, Any], summary: dict[str, Any]) -> None:
    if (
        policy["request_cap"] != 2
        or policy["maximum_attempts_per_source"] != 1
        or policy["per_response_body_byte_cap"] != acquire.CAP
        or policy["total_body_byte_cap"] != 2 * acquire.CAP
        or policy["shared_scheduler"] is not True
        or any(
            policy[key] is not False
            for key in (
                "automatic_retries",
                "automatic_resume",
                "prior_budgets_reset",
                "market_data_access",
                "licensed_report_access",
                "first_public_time_certification",
                "independent_factual_qa_passed",
                "full_research_scale_extraction",
            )
        )
    ):
        raise ValueError("API_FOLLOWUP_POLICY_INVALID")
    rows = manifest["entries"]
    urls = {row["url"] for row in rows}
    if rows != select(summary) or len(rows) != 2 or len(urls) != 2:
        raise ValueError("API_FOLLOWUP_SELECTION_CHANGED")
    for row in rows:
        documents.validate_url(row["url"], urls)
        if (
            row["form"] not in {"8-K", "8-K/A"}
            or not leads.ACCESSION.fullmatch(row["accession"])
            or not row["url"].endswith("/" + row["accession"] + ".txt")
            or leads.cik_number(row["index_filer_cik"]) != row["index_filer_cik"]
        ):
            raise ValueError("API_FOLLOWUP_SOURCE_IDENTITY_INVALID")


def preflight() -> tuple[dict[str, Any], dict[str, Any], str, list[str]]:
    _, _, dependencies = review.preflight()
    registry = json.loads(REGISTRY.read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("API_FOLLOWUP_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("API_FOLLOWUP_REGISTERED_FILE_CHANGED")
    policy = json.loads(POLICY.read_bytes())
    if (
        sec.file_sha(SOURCE) != policy["source_manifest_sha256"]
        or sec.file_sha(acquire.SUMMARY) != policy["metadata_summary_sha256"]
        or sec.file_sha(acquire.REGISTRY) != policy["acquisition_extension_sha256"]
        or sec.file_sha(review.REGISTRY) != policy["review_extension_sha256"]
    ):
        raise ValueError("API_FOLLOWUP_INPUT_CHANGED")
    manifest = json.loads(SOURCE.read_bytes())
    summary = json.loads(acquire.SUMMARY.read_bytes())
    if manifest["source_summary_sha256"] != policy["metadata_summary_sha256"]:
        raise ValueError("API_FOLLOWUP_MANIFEST_BINDING_INVALID")
    validate(policy, manifest, summary)
    binding = sec.sha(
        base.canonical({"registry": registry, "source": policy["source_manifest_sha256"]})
    )
    return policy, manifest, binding, [*dependencies, *REGISTERED]


def run(command: str) -> dict[str, Any]:
    policy, manifest, binding, dependencies = preflight()
    contact = sec.private_contact(ROOT)
    if command == "validate":
        del contact
        return {"status": "OFFLINE_READY", "planned_sources": 2, "network_requests": 0}
    if command != "acquire":
        raise ValueError("API_FOLLOWUP_COMMAND_INVALID")
    agent = "CorporateEventAlphaResearch/api-march-v1 (" + contact + ")"
    del contact
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    acquire.guard(dependencies)
    OUTPUT.mkdir(exist_ok=False)
    base.immutable(
        OUTPUT / "registered-plan.json",
        {"binding": binding, "source_sha256": policy["source_manifest_sha256"]},
    )
    urls = {row["url"] for row in manifest["entries"]}
    statuses: list[dict[str, Any]] = []
    stop_reason = None
    with sec.Scheduler(PRIVATE) as scheduler:
        before = dict(scheduler.state().get("attempts_by_url", {}))
        acquire.validate_scheduler(before, before, urls)
        base.immutable(OUTPUT / "scheduler-before.json", before)
        for index, entry in enumerate(manifest["entries"], 1):
            state = acquire.acquire_one(
                entry, OUTPUT / f"source-{index:02}", binding, scheduler, agent, context
            )
            statuses.append(
                {
                    "entry_index": index,
                    "status": state["status"],
                    "attempts": state["attempts"],
                    "received_body_bytes": state["received_body_bytes"],
                }
            )
            acquire.validate_scheduler(
                before, dict(scheduler.state().get("attempts_by_url", {})), urls
            )
            if state["status"] != "COMPLETED_SOURCE_VALIDATION_ONLY":
                stop_reason = state["stop_reason"]
                break
    sys.addaudithook(
        lambda event, args: (
            (_ for _ in ()).throw(RuntimeError("API_FOLLOWUP_REVIEW_NETWORK_DENIED"))
            if event.startswith(("socket.", "http.client."))
            else None
        )
    )
    sources, passages = [], []
    for item in statuses:
        for attempt in item["attempts"]:
            if attempt["outcome"] != "SOURCE_VALIDATED":
                continue
            index = item["entry_index"]
            raw = sec.Cache(OUTPUT / f"source-{index:02}").read(attempt["sha256"])
            source, rows = review.inspect_source(manifest["entries"][index - 1], raw)
            if (
                len(raw) != attempt["bytes"]
                or source["container_validation"] != attempt["validation"]
            ):
                raise ValueError("API_FOLLOWUP_SOURCE_REPLAY_MISMATCH")
            sources.append(source)
            passages.extend(rows)
    received = sum(item["received_body_bytes"] for item in statuses)
    if received > 2 * acquire.CAP:
        raise ValueError("API_FOLLOWUP_BYTE_BUDGET_EXCEEDED")
    result = {
        "version": "repurchase-api-march-followup-v1",
        "status": "SOURCE_CONTEXT_REPLAY_COMPLETE"
        if len(statuses) == 2 and stop_reason is None
        else "STOPPED",
        "stop_reason": stop_reason,
        "reserved_attempts": sum(len(item["attempts"]) for item in statuses),
        "validated_sources": len(sources),
        "received_body_bytes": received,
        "sources": sources,
        "keyword_passages": len(passages),
        "source_scope": "Visible text in two March filings; no claim about other disclosures.",
        "first_public_times_certified": 0,
        "research_qualifying_events_added": 0,
        "independent_factual_qa_passed": False,
        "prior_budgets_reset": 0,
        "licensed_report_accesses": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
        "firewall_counter_scope": "This SEC-only check; the separate owner-run pilot is excluded.",
    }
    base.immutable(OUTPUT / "summary.json", result)
    base.immutable(OUTPUT / "passages.json", {"passages": passages})
    base.immutable(
        OUTPUT / "receipt.json",
        {
            "summary_sha256": sec.file_sha(OUTPUT / "summary.json"),
            "passages_sha256": sec.file_sha(OUTPUT / "passages.json"),
            "binding": binding,
        },
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("validate", "acquire"))
    args = parser.parse_args()
    try:
        result = run(args.command)
        print(json.dumps({key: value for key, value in result.items() if key != "sources"}))
    except Exception as error:
        print(json.dumps({"status": "API_FOLLOWUP_STOPPED", "reason": base.safe_reason(error)}))
        raise SystemExit(2) from None
