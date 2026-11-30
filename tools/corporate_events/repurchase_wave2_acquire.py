"""Acquire and inspect a fixed, small second wave of SEC filing leads."""

from __future__ import annotations

import argparse
import json
import ssl
import sys
from collections import Counter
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
OUTPUT = PRIVATE / "repurchase-wave2-acquisition-v1"
SELECTION = PRIVATE / "repurchase-wave2-selection-v2/manifest.json"
SELECTION_RECEIPT = PRIVATE / "repurchase-wave2-selection-v2/receipt.json"
SELECTION_REGISTRY = PROTOCOL / "repurchase-wave2-selection-extension-v2.json"
POLICY = PROTOCOL / "repurchase-wave2-acquisition-policy-v1.json"
REGISTRY = PROTOCOL / "repurchase-wave2-acquisition-extension-v1.json"
REGISTERED = {
    "tools/corporate_events/repurchase_wave2_acquire.py",
    "tests/older_action_leads/test_wave2_acquire.py",
    "protocols/corporate-event-alpha-v1/repurchase-wave2-acquisition-policy-v1.json",
}
COUNT = 20
CAP = 8_388_608


def source_entries(selection: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "case_key": "WAVE2_" + row["accession"],
            "url": row["source_url"],
            "accession": row["accession"],
            "filed": row["filed"],
            "form": row["form"],
            "index_filer_cik": row["cik_from_historical_index"],
        }
        for row in selection["entries"]
    ]


def validate(policy: dict[str, Any], selection: dict[str, Any]) -> list[dict[str, Any]]:
    if (
        policy["request_cap"] != COUNT
        or policy["maximum_attempts_per_source"] != 1
        or policy["per_response_body_byte_cap"] != CAP
        or policy["total_body_byte_cap"] != COUNT * CAP
        or policy["minimum_request_start_spacing_seconds"] != 0.5
        or policy["parallel_requests"] != 1
        or policy["host"] != "www.sec.gov"
        or policy["shared_scheduler"] is not True
        or any(
            policy[name] is not False
            for name in (
                "automatic_retries",
                "automatic_resume",
                "redirects",
                "fallback",
                "prior_budgets_reset",
                "event_certification",
                "independent_factual_qa_passed",
                "first_public_time_certification",
                "full_research_scale_extraction",
                "market_data_access",
                "licensed_report_access",
            )
        )
    ):
        raise ValueError("WAVE2_ACQUISITION_POLICY_INVALID")
    rows = source_entries(selection)
    urls = {row["url"] for row in rows}
    years = Counter(row["filed"][:4] for row in rows)
    if (
        len(rows) != COUNT
        or len(urls) != COUNT
        or len({row["accession"] for row in rows}) != COUNT
        or years != Counter({str(year): 2 for year in range(2006, 2016)})
    ):
        raise ValueError("WAVE2_ACQUISITION_SELECTION_INVALID")
    for row in rows:
        documents.validate_url(row["url"], urls)
        cik = leads.cik_number(row["index_filer_cik"])
        expected = f"https://www.sec.gov/Archives/edgar/data/{cik}/{row['accession']}.txt"
        if (
            row["url"] != expected
            or row["form"] not in {"8-K", "8-K/A"}
            or not leads.ACCESSION.fullmatch(row["accession"])
        ):
            raise ValueError("WAVE2_ACQUISITION_SOURCE_IDENTITY_INVALID")
    return rows


def preflight() -> tuple[dict[str, Any], list[dict[str, Any]], str, list[str]]:
    _, _, dependencies = review.preflight()
    registry = json.loads(REGISTRY.read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("WAVE2_ACQUISITION_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("WAVE2_ACQUISITION_REGISTERED_FILE_CHANGED")
    policy = json.loads(POLICY.read_bytes())
    if (
        sec.file_sha(SELECTION) != policy["selection_manifest_sha256"]
        or sec.file_sha(SELECTION_RECEIPT) != policy["selection_receipt_sha256"]
        or sec.file_sha(SELECTION_REGISTRY) != policy["selection_extension_sha256"]
        or sec.file_sha(acquire.REGISTRY) != policy["prior_acquisition_extension_sha256"]
        or sec.file_sha(review.REGISTRY) != policy["prior_review_extension_sha256"]
    ):
        raise ValueError("WAVE2_ACQUISITION_DEPENDENCY_CHANGED")
    selection_registry = json.loads(SELECTION_REGISTRY.read_bytes())
    for name, digest in selection_registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("WAVE2_ACQUISITION_SELECTION_CODE_CHANGED")
        dependencies.append(name)
    receipt = json.loads(SELECTION_RECEIPT.read_bytes())
    if receipt["manifest_sha256"] != policy["selection_manifest_sha256"]:
        raise ValueError("WAVE2_ACQUISITION_SELECTION_BINDING_INVALID")
    selection = json.loads(SELECTION.read_bytes())
    rows = validate(policy, selection)
    binding = sec.sha(
        base.canonical({"registry": registry, "selection": policy["selection_manifest_sha256"]})
    )
    return policy, rows, binding, [*dependencies, *REGISTERED]


def run(command: str) -> dict[str, Any]:
    policy, rows, binding, dependencies = preflight()
    contact = sec.private_contact(ROOT)
    if command == "validate":
        del contact
        return {"status": "OFFLINE_READY", "planned_sources": COUNT, "network_requests": 0}
    if command != "acquire":
        raise ValueError("WAVE2_ACQUISITION_COMMAND_INVALID")
    agent = "CorporateEventAlphaResearch/wave2-v1 (" + contact + ")"
    del contact
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    acquire.guard(dependencies)
    OUTPUT.mkdir(exist_ok=False)
    base.immutable(
        OUTPUT / "registered-plan.json",
        {"binding": binding, "selection_sha256": policy["selection_manifest_sha256"]},
    )
    urls = {row["url"] for row in rows}
    statuses: list[dict[str, Any]] = []
    stop_reason = None
    with sec.Scheduler(PRIVATE) as scheduler:
        before = dict(scheduler.state().get("attempts_by_url", {}))
        acquire.validate_scheduler(before, before, urls)
        base.immutable(OUTPUT / "scheduler-before.json", before)
        for index, entry in enumerate(rows, 1):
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
            if index % 5 == 0:
                print(json.dumps({"validated_sources": index, "request_cap": COUNT}), flush=True)
    sys.addaudithook(
        lambda event, args: (
            (_ for _ in ()).throw(RuntimeError("WAVE2_REVIEW_NETWORK_DENIED"))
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
            source, found = review.inspect_source(rows[index - 1], raw)
            if (
                len(raw) != attempt["bytes"]
                or source["container_validation"] != attempt["validation"]
            ):
                raise ValueError("WAVE2_ACQUISITION_SOURCE_REPLAY_MISMATCH")
            sources.append(source)
            passages.extend(found)
    received = sum(item["received_body_bytes"] for item in statuses)
    if received > COUNT * CAP:
        raise ValueError("WAVE2_ACQUISITION_BYTE_BUDGET_EXCEEDED")
    render_counts = Counter(c["render_status"] for s in sources for c in s["components"])
    categories = Counter(row["category"] for row in passages)
    result = {
        "version": "repurchase-wave2-acquisition-v1",
        "status": "BOUNDED_SOURCE_REVIEW_READY"
        if len(statuses) == COUNT and stop_reason is None
        else "STOPPED",
        "stop_reason": stop_reason,
        "source_statuses": statuses,
        "sources": sources,
        "reserved_attempts": sum(len(item["attempts"]) for item in statuses),
        "validated_sources": len(sources),
        "received_body_bytes": received,
        "components": sum(len(source["components"]) for source in sources),
        "render_status_counts": dict(render_counts),
        "keyword_passages": len(passages),
        "provisional_category_counts": dict(categories),
        "sources_with_candidate_passages": len(
            {row["accession"] for row in passages if row["category"] == "CANDIDATE"}
        ),
        "independent_factual_qa_passed": False,
        "first_public_times_certified": 0,
        "research_qualifying_events_added": 0,
        "prior_budgets_reset": 0,
        "licensed_report_accesses": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
        "firewall_counter_scope": "This SEC-only batch; separate owner-run pilot excluded.",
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
        print(
            json.dumps(
                {
                    key: value
                    for key, value in result.items()
                    if key not in {"sources", "source_statuses"}
                }
            )
        )
    except Exception as error:
        print(
            json.dumps({"status": "WAVE2_ACQUISITION_STOPPED", "reason": base.safe_reason(error)})
        )
        raise SystemExit(2) from None
