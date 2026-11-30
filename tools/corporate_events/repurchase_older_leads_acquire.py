"""Acquire seven fixed SEC leads with one bounded, separately journalled attempt each."""

from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repurchase_older_action_leads as leads  # noqa: E402
import sec_document_client as documents  # noqa: E402
import sec_prior_lead_acquisition as prior  # noqa: E402
import sec_prior_lead_chunked as chunked  # noqa: E402
import sec_timing_diagnostics as base  # noqa: E402
import sec_two_archive_ranges as ranges  # noqa: E402

sec = prior.sec
ROOT, PRIVATE, PROTOCOL = prior.ROOT, prior.PRIVATE, prior.PROTOCOL
OUTPUT = PRIVATE / "repurchase-older-leads-acquisition-v1"
SOURCE = PRIVATE / "repurchase-older-leads-source-manifest-v1.json"
SUMMARY = PRIVATE / "repurchase-older-action-leads-v1/summary.json"
POLICY = PROTOCOL / "repurchase-older-leads-acquisition-policy-v1.json"
REGISTRY = PROTOCOL / "repurchase-older-leads-acquisition-extension-v1.json"
DEPENDENCIES = (
    PROTOCOL / "repurchase-older-action-leads-extension-v1.json",
    PROTOCOL / "sec-prior-lead-acquisition-extension-v1.json",
    PROTOCOL / "sec-prior-lead-chunked-extension-v2.json",
)
REGISTERED = {
    "tools/corporate_events/repurchase_older_leads_acquire.py",
    "tests/older_action_leads/test_older_leads_acquire.py",
    "protocols/corporate-event-alpha-v1/repurchase-older-leads-acquisition-policy-v1.json",
}
COUNT = 7
CAP = 8_388_608
TOTAL = COUNT * CAP


def selected_entries(summary: dict[str, Any]) -> list[dict[str, Any]]:
    entries = []
    for case in summary["cases"]:
        for candidate in case["candidates"]:
            if not candidate["cached_keyword_search_hit"]:
                continue
            entries.append(
                {
                    "case_key": case["case_key"],
                    "url": "https://www.sec.gov/Archives/" + candidate["filing_path"],
                    "accession": candidate["accession"],
                    "filed": candidate["filed"],
                    "form": candidate["form"],
                    "index_filer_cik": case["index_filer_cik"],
                }
            )
    return sorted(entries, key=lambda row: (row["filed"], row["accession"], row["case_key"]))


def validate_plan(
    policy: dict[str, Any], manifest: dict[str, Any], summary: dict[str, Any]
) -> None:
    if (
        policy["request_cap"] != COUNT
        or policy["maximum_attempts_per_source"] != 1
        or policy["per_response_body_byte_cap"] != CAP
        or policy["total_body_byte_cap"] != TOTAL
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
                "full_research_scale_extraction",
                "market_data_access",
                "licensed_report_access",
            )
        )
    ):
        raise ValueError("OLDER_ACQUISITION_POLICY_INVALID")
    rows = manifest["entries"]
    if rows != selected_entries(summary) or len(rows) != COUNT:
        raise ValueError("OLDER_ACQUISITION_SELECTION_CHANGED")
    urls = {row["url"] for row in rows}
    if len(urls) != COUNT:
        raise ValueError("OLDER_ACQUISITION_DUPLICATE_URL")
    for row in rows:
        documents.validate_url(row["url"], urls)
        if (
            row["form"] != "8-K"
            or not leads.ACCESSION.fullmatch(row["accession"])
            or not row["url"].endswith("/" + row["accession"] + ".txt")
            or leads.cik_number(row["index_filer_cik"]) != row["index_filer_cik"]
        ):
            raise ValueError("OLDER_ACQUISITION_IDENTITY_INVALID")


def validate_scheduler(before: dict[str, int], after: dict[str, int], urls: set[str]) -> None:
    if any(before.get(url, 0) != 0 for url in urls):
        raise ValueError("OLDER_ACQUISITION_PREVIOUS_ATTEMPT_EXISTS")
    if any(after.get(url, 0) not in {0, 1} for url in urls):
        raise ValueError("OLDER_ACQUISITION_ATTEMPT_CAP_EXCEEDED")
    if any(after.get(key) != value for key, value in before.items() if key not in urls):
        raise ValueError("OLDER_ACQUISITION_PRIOR_ATTEMPTS_CHANGED")
    if set(after) - set(before) - urls:
        raise ValueError("OLDER_ACQUISITION_UNREGISTERED_ATTEMPT")


def acquire_one(
    entry: dict[str, Any],
    root: Path,
    binding: str,
    scheduler: Any,
    agent: str,
    context: ssl.SSLContext,
    factory: Any = None,
) -> dict[str, Any]:
    """Use the previously tested one-source transport without resetting its ledger."""
    old_urls, old_target = prior.URLS, chunked.TARGET
    prior.URLS, chunked.TARGET = [entry["url"]], entry["url"]
    try:
        ledger = chunked.Ledger(root, binding)
        if ledger.state["status"] != "READY" or ledger.state["attempts"]:
            raise ValueError("OLDER_ACQUISITION_NO_AUTOMATIC_RESUME")
        try:
            if scheduler.attempts_used(entry["url"]) != 0:
                raise ValueError("OLDER_ACQUISITION_PREVIOUS_ATTEMPT_EXISTS")
            scheduler.start(time.time() + 300)
            ledger.reserve(entry["url"])
            scheduler.record_attempt(entry["url"])
            ledger.state["attempts"][-1]["http_attempt_started"] = True
            ledger.save()
            if factory is None:
                chunked.receive(entry, agent, ledger, context)
            else:
                chunked.receive(entry, agent, ledger, context, factory)
            ledger.state["status"] = "COMPLETED_SOURCE_VALIDATION_ONLY"
            ledger.save()
        except Exception as error:
            reason = base.safe_reason(error)
            if ledger.state["attempts"]:
                attempt = ledger.state["attempts"][-1]
                if attempt["outcome"] == "RESERVED":
                    attempt["outcome"] = reason
                    fragment = root / "response-01.part"
                    if fragment.exists():
                        attempt["partial_locator"] = fragment.name
                        attempt["partial_sha256"] = ranges.sha_file(fragment)
                if attempt["status"] == 429:
                    scheduler.hold(
                        sec.retry_after_seconds(
                            attempt["headers"].get("retry-after"), sec.utc_now()
                        ),
                        reason,
                    )
                if attempt["status"] in {403, 429}:
                    scheduler.block(reason)
            prior.safe_stop(ledger, reason)
        return cast(dict[str, Any], ledger.state)
    finally:
        prior.URLS, chunked.TARGET = old_urls, old_target


def preflight() -> tuple[dict[str, Any], dict[str, Any], str, list[str]]:
    sec.preflight()
    registry = json.loads(REGISTRY.read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("OLDER_ACQUISITION_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("OLDER_ACQUISITION_REGISTERED_FILE_CHANGED")
    policy = json.loads(POLICY.read_bytes())
    expected_dependencies = {
        str(path.relative_to(ROOT)).replace("\\", "/") for path in DEPENDENCIES
    }
    expected_dependencies |= {
        "tools/corporate_events/sec_document_client.py",
        "tools/corporate_events/sec_timing_diagnostics.py",
        "tools/corporate_events/sec_two_archive_ranges.py",
    }
    if set(policy["dependency_sha256"]) != expected_dependencies:
        raise ValueError("OLDER_ACQUISITION_DEPENDENCY_SCOPE_INVALID")
    for name, digest in policy["dependency_sha256"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("OLDER_ACQUISITION_DEPENDENCY_CHANGED")
    dependency_files: list[str] = []
    for path in DEPENDENCIES:
        extension = json.loads(path.read_bytes())
        for name, digest in extension["files"].items():
            if sec.file_sha(ROOT / name) != digest:
                raise ValueError("OLDER_ACQUISITION_DEPENDENCY_CHANGED")
            dependency_files.append(name)
    if sec.file_sha(SOURCE) != policy["source_manifest_sha256"]:
        raise ValueError("OLDER_ACQUISITION_SOURCE_MANIFEST_CHANGED")
    manifest = json.loads(SOURCE.read_bytes())
    if sec.file_sha(SUMMARY) != manifest["source_summary_sha256"]:
        raise ValueError("OLDER_ACQUISITION_LEAD_SUMMARY_CHANGED")
    summary = json.loads(SUMMARY.read_bytes())
    validate_plan(policy, manifest, summary)
    binding = sec.sha(
        base.canonical({"registry": registry, "source": policy["source_manifest_sha256"]})
    )
    return policy, manifest, binding, dependency_files


def guard(dependencies: list[str]) -> None:
    sec.EXTENSION_FILES = (*sec.EXTENSION_FILES, *REGISTERED, *dependencies)
    sec.install_firewall()

    def audit(event: str, args: tuple[Any, ...]) -> None:
        if event in {"open", "os.listdir", "os.scandir"} and args:
            raw = args[0]
            if isinstance(raw, (str, bytes, os.PathLike)):
                path = Path(os.fsdecode(raw)).resolve()
                if path == leads.PILOT.resolve() or leads.PILOT.resolve() in path.parents:
                    raise RuntimeError("OLDER_ACQUISITION_LICENSED_REPORT_ACCESS_DENIED")

    sys.addaudithook(audit)


def run(command: str) -> dict[str, Any]:
    policy, manifest, binding, dependencies = preflight()
    contact = sec.private_contact(ROOT)
    if command == "validate":
        del contact
        return {"status": "OFFLINE_READY", "sources": COUNT, "network_requests": 0}
    if command != "acquire":
        raise ValueError("OLDER_ACQUISITION_COMMAND_INVALID")
    agent = "CorporateEventAlphaResearch/older-leads-v1 (" + contact + ")"
    del contact
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    guard(dependencies)
    OUTPUT.mkdir(exist_ok=False)
    base.immutable(
        OUTPUT / "registered-plan.json",
        {"binding": binding, "source_sha256": policy["source_manifest_sha256"]},
    )
    statuses: list[dict[str, Any]] = []
    urls = {row["url"] for row in manifest["entries"]}
    stop_reason = None
    with sec.Scheduler(PRIVATE) as scheduler:
        before = dict(scheduler.state().get("attempts_by_url", {}))
        validate_scheduler(before, before, urls)
        base.immutable(OUTPUT / "scheduler-before.json", before)
        for index, entry in enumerate(manifest["entries"], start=1):
            state = acquire_one(
                entry, OUTPUT / f"source-{index:02}", binding, scheduler, agent, context
            )
            attempts = state["attempts"]
            if len(attempts) > 1:
                raise ValueError("OLDER_ACQUISITION_PER_SOURCE_ATTEMPT_EXCEEDED")
            statuses.append(
                {
                    "entry_index": index,
                    "status": state["status"],
                    "attempts": attempts,
                    "received_body_bytes": state["received_body_bytes"],
                }
            )
            validate_scheduler(before, dict(scheduler.state().get("attempts_by_url", {})), urls)
            if state["status"] != "COMPLETED_SOURCE_VALIDATION_ONLY":
                stop_reason = state["stop_reason"]
                break
            print(json.dumps({"validated_sources": index, "request_cap": COUNT}), flush=True)
    sys.addaudithook(
        lambda event, args: (
            (_ for _ in ()).throw(RuntimeError("OLDER_ACQUISITION_REPLAY_NETWORK_DENIED"))
            if event.startswith(("socket.", "http.client."))
            else None
        )
    )
    validated = 0
    for item in statuses:
        for attempt in item["attempts"]:
            if attempt["outcome"] == "SOURCE_VALIDATED":
                source_root = OUTPUT / f"source-{item['entry_index']:02}"
                raw = sec.Cache(source_root).read(attempt["sha256"])
                entry = manifest["entries"][item["entry_index"] - 1]
                if (
                    len(raw) != attempt["bytes"]
                    or prior.check_submission(raw, entry) != attempt["validation"]
                ):
                    raise ValueError("OLDER_ACQUISITION_CACHE_REPLAY_FAILED")
                validated += 1
    received = sum(item["received_body_bytes"] for item in statuses)
    if received > TOTAL:
        raise ValueError("OLDER_ACQUISITION_TOTAL_BUDGET_EXCEEDED")
    result = {
        "version": "repurchase-older-leads-acquisition-v1",
        "status": "COMPLETED_SOURCE_VALIDATION_ONLY"
        if len(statuses) == COUNT and stop_reason is None
        else "STOPPED",
        "stop_reason": stop_reason,
        "reserved_attempts": sum(len(item["attempts"]) for item in statuses),
        "validated_sources": validated,
        "received_body_bytes": received,
        "source_cap": COUNT,
        "per_response_byte_cap": CAP,
        "total_body_byte_cap": TOTAL,
        "sources": statuses,
        "event_extraction_performed": False,
        "public_times_certified": 0,
        "research_qualifying_events_added": 0,
        "prior_budgets_reset": 0,
        "original_718_sample_changes": 0,
        "licensed_report_accesses": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
        "firewall_counter_scope": "This SEC-only run; the separate owner-run pilot is excluded.",
    }
    base.immutable(OUTPUT / "summary.json", result)
    base.immutable(
        OUTPUT / "receipt.json",
        {
            "summary_sha256": sec.file_sha(OUTPUT / "summary.json"),
            "binding": binding,
            "source_manifest_sha256": policy["source_manifest_sha256"],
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
        print(
            json.dumps({"status": "OLDER_ACQUISITION_STOPPED", "reason": base.safe_reason(error)})
        )
        raise SystemExit(2) from None
