"""Check untouched filings after a bounded source stopped at its size cap."""

from __future__ import annotations

import argparse
import json
import ssl
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repurchase_older_leads_acquire as acquire  # noqa: E402
import repurchase_older_leads_review as review  # noqa: E402
import repurchase_wave2_acquire as wave  # noqa: E402
import sec_timing_diagnostics as base  # noqa: E402

sec = acquire.sec
ROOT, PRIVATE, PROTOCOL = acquire.ROOT, acquire.PRIVATE, acquire.PROTOCOL
OUTPUT = PRIVATE / "repurchase-wave2-remaining-v1"
POLICY = PROTOCOL / "repurchase-wave2-remaining-policy-v1.json"
REGISTRY = PROTOCOL / "repurchase-wave2-remaining-extension-v1.json"
REGISTERED = {
    "tools/corporate_events/repurchase_wave2_remaining.py",
    "tests/older_action_leads/test_wave2_remaining.py",
    "protocols/corporate-event-alpha-v1/repurchase-wave2-remaining-policy-v1.json",
}
CAP_REASON = "LEAD_CHUNKED_BODY_CAP_OR_TERMINATOR_UNVERIFIED"


def remaining_entries(
    policy: dict[str, Any], rows: list[dict[str, Any]], old: dict[str, Any]
) -> list[dict[str, Any]]:
    if (
        policy["first_original_position"] != 13
        or policy["request_cap"] != 8
        or policy["maximum_attempts_per_source"] != 1
        or policy["per_response_body_byte_cap"] != wave.CAP
        or policy["total_body_byte_cap"] != 8 * wave.CAP
        or policy["shared_scheduler"] is not True
        or any(
            policy[name] is not False
            for name in (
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
        raise ValueError("WAVE2_REMAINING_POLICY_INVALID")
    statuses = old["source_statuses"]
    if (
        len(rows) != 20
        or old["status"] != "STOPPED"
        or old["stop_reason"] != CAP_REASON
        or old["validated_sources"] != 11
        or old["reserved_attempts"] != 12
        or len(statuses) != 12
        or [x["entry_index"] for x in statuses] != list(range(1, 13))
    ):
        raise ValueError("WAVE2_REMAINING_PRIOR_FRAME_INVALID")
    for index, item in enumerate(statuses):
        if len(item["attempts"]) != 1 or item["attempts"][0]["url"] != rows[index]["url"]:
            raise ValueError("WAVE2_REMAINING_PRIOR_IDENTITY_MISMATCH")
    final = statuses[-1]["attempts"][0]
    if final["status"] != 200 or final["bytes"] != wave.CAP or not final.get("partial_sha256"):
        raise ValueError("WAVE2_REMAINING_PRIOR_STOP_INVALID")
    result = rows[12:]
    if len(result) != 8 or {r["url"] for r in result} & {r["url"] for r in rows[:12]}:
        raise ValueError("WAVE2_REMAINING_SCOPE_INVALID")
    return result


def may_continue(state: dict[str, Any]) -> bool:
    if state["status"] == "COMPLETED_SOURCE_VALIDATION_ONLY":
        return True
    attempts = state["attempts"]
    return bool(
        state["status"] == "STOPPED"
        and state["stop_reason"] == CAP_REASON
        and len(attempts) == 1
        and attempts[0]["status"] == 200
        and attempts[0]["bytes"] == wave.CAP
        and attempts[0].get("partial_sha256")
    )


def preflight() -> tuple[dict[str, Any], list[dict[str, Any]], str, list[str]]:
    _, rows, _, dependencies = wave.preflight()
    registry = json.loads(REGISTRY.read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("WAVE2_REMAINING_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("WAVE2_REMAINING_REGISTERED_FILE_CHANGED")
    policy = json.loads(POLICY.read_bytes())
    checks = {
        wave.OUTPUT / "summary.json": policy["prior_summary_sha256"],
        wave.OUTPUT / "receipt.json": policy["prior_receipt_sha256"],
        wave.OUTPUT / "source-12/state.json": policy["prior_stopped_state_sha256"],
        wave.OUTPUT / "source-12/response-01.part": policy["prior_partial_sha256"],
        wave.REGISTRY: policy["prior_acquisition_extension_sha256"],
    }
    for path, digest in checks.items():
        if sec.file_sha(path) != digest:
            raise ValueError("WAVE2_REMAINING_PRIOR_EVIDENCE_CHANGED")
    old = json.loads((wave.OUTPUT / "summary.json").read_bytes())
    selected = remaining_entries(policy, rows, old)
    binding = sec.sha(
        base.canonical({"registry": registry, "prior_summary": policy["prior_summary_sha256"]})
    )
    return policy, selected, binding, [*dependencies, *REGISTERED, *wave.REGISTERED]


def run(command: str) -> dict[str, Any]:
    policy, rows, binding, dependencies = preflight()
    contact = sec.private_contact(ROOT)
    if command == "validate":
        del contact
        return {"status": "OFFLINE_READY", "planned_untouched_sources": 8, "network_requests": 0}
    if command != "acquire":
        raise ValueError("WAVE2_REMAINING_COMMAND_INVALID")
    agent = "CorporateEventAlphaResearch/wave2-remaining-v1 (" + contact + ")"
    del contact
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    acquire.guard(dependencies)
    OUTPUT.mkdir(exist_ok=False)
    base.immutable(
        OUTPUT / "registered-plan.json",
        {"binding": binding, "prior_summary_sha256": policy["prior_summary_sha256"]},
    )
    urls = {row["url"] for row in rows}
    statuses: list[dict[str, Any]] = []
    stop_reason = None
    with sec.Scheduler(PRIVATE) as scheduler:
        before = dict(scheduler.state().get("attempts_by_url", {}))
        acquire.validate_scheduler(before, before, urls)
        base.immutable(OUTPUT / "scheduler-before.json", before)
        for position, entry in enumerate(rows, 13):
            state = acquire.acquire_one(
                entry, OUTPUT / f"source-{position:02}", binding, scheduler, agent, context
            )
            statuses.append(
                {
                    "entry_index": position,
                    "status": state["status"],
                    "stop_reason": state["stop_reason"],
                    "attempts": state["attempts"],
                    "received_body_bytes": state["received_body_bytes"],
                }
            )
            acquire.validate_scheduler(
                before, dict(scheduler.state().get("attempts_by_url", {})), urls
            )
            if not may_continue(state):
                stop_reason = state["stop_reason"]
                break
            print(
                json.dumps({"untouched_sources_checked": len(statuses), "request_cap": 8}),
                flush=True,
            )
    sys.addaudithook(
        lambda event, args: (
            (_ for _ in ()).throw(RuntimeError("WAVE2_REMAINING_REVIEW_NETWORK_DENIED"))
            if event.startswith(("socket.", "http.client."))
            else None
        )
    )
    sources, passages = [], []
    for item in statuses:
        for attempt in item["attempts"]:
            if attempt["outcome"] != "SOURCE_VALIDATED":
                continue
            position = item["entry_index"]
            raw = sec.Cache(OUTPUT / f"source-{position:02}").read(attempt["sha256"])
            source, found = review.inspect_source(rows[position - 13], raw)
            if (
                len(raw) != attempt["bytes"]
                or source["container_validation"] != attempt["validation"]
            ):
                raise ValueError("WAVE2_REMAINING_SOURCE_REPLAY_MISMATCH")
            sources.append(source)
            passages.extend(found)
    received = sum(item["received_body_bytes"] for item in statuses)
    if received > 8 * wave.CAP:
        raise ValueError("WAVE2_REMAINING_BYTE_BUDGET_EXCEEDED")
    categories = Counter(row["category"] for row in passages)
    result = {
        "version": "repurchase-wave2-remaining-v1",
        "status": "UNTOUCHED_SOURCES_CHECKED"
        if len(statuses) == 8 and stop_reason is None
        else "STOPPED",
        "stop_reason": stop_reason,
        "source_statuses": statuses,
        "sources": sources,
        "reserved_attempts": sum(len(item["attempts"]) for item in statuses),
        "validated_sources": len(sources),
        "size_capped_sources": sum(item["stop_reason"] == CAP_REASON for item in statuses),
        "received_body_bytes": received,
        "components": sum(len(source["components"]) for source in sources),
        "keyword_passages": len(passages),
        "provisional_category_counts": dict(categories),
        "sources_with_candidate_passages": len(
            {row["accession"] for row in passages if row["category"] == "CANDIDATE"}
        ),
        "independent_factual_qa_passed": False,
        "first_public_times_certified": 0,
        "research_qualifying_events_added": 0,
        "prior_budgets_reset": 0,
        "original_stopped_fragment_preserved": True,
        "licensed_report_accesses": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
        "firewall_counter_scope": "This SEC-only follow-up; separate owner-run pilot excluded.",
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
        print(json.dumps({"status": "WAVE2_REMAINING_STOPPED", "reason": base.safe_reason(error)}))
        raise SystemExit(2) from None
