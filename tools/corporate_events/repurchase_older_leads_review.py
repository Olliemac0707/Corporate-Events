"""Replay seven bounded SEC sources and retain source-linked development passages."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bounded_repurchase_rules_v3 as rules  # noqa: E402
import repurchase_older_leads_acquire as acquire  # noqa: E402
import sec_prior_lead_acquisition as prior  # noqa: E402
import sec_timing_diagnostics as base  # noqa: E402

sec = acquire.sec
ROOT, PRIVATE, PROTOCOL = acquire.ROOT, acquire.PRIVATE, acquire.PROTOCOL
OUTPUT = PRIVATE / "repurchase-older-leads-review-v1"
POLICY = PROTOCOL / "repurchase-older-leads-review-policy-v1.json"
REGISTRY = PROTOCOL / "repurchase-older-leads-review-extension-v1.json"
REGISTERED = {
    "tools/corporate_events/repurchase_older_leads_review.py",
    "tests/older_action_leads/test_older_leads_review.py",
    "protocols/corporate-event-alpha-v1/repurchase-older-leads-review-policy-v1.json",
}


def inspect_source(
    entry: dict[str, Any], raw: bytes
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    proof = prior.check_submission(raw, entry)
    documents, header = rules.p.base.resolve_submission(raw, entry["accession"])
    components = []
    passages: list[dict[str, Any]] = []
    for doc in documents:
        rendered = rules.render(doc)
        text = rendered["text"]
        rows = rules.scan(doc, text, entry["form"], entry["index_filer_cik"]) if text else []
        for row in rows:
            passages.append(
                {
                    "case_key": entry["case_key"],
                    "accession": entry["accession"],
                    "component_form": doc.form,
                    "component_filename": doc.filename,
                    **row,
                }
            )
        components.append(
            {
                "form": doc.form,
                "filename": doc.filename,
                "sha256": doc.sha256,
                "container_byte_start": doc.start,
                "container_byte_end": doc.end,
                "render_status": rendered["status"],
                "visible_text_sha256": sec.sha(text.encode("utf-8")) if text else None,
                "keyword_passages": len(rows),
            }
        )
    return (
        {
            "case_key": entry["case_key"],
            "accession": entry["accession"],
            "source_filed": entry["filed"],
            "container_sha256": sec.sha(raw),
            "container_validation": proof,
            "acceptance_raw": header.get("acceptance_raw"),
            "acceptance_timezone_verified": False,
            "unsupported_container_blocks": header["unsupported_container_blocks"],
            "components": components,
            "first_public_time_certified": False,
            "independent_factual_qa_passed": False,
            "absence_of_other_disclosure_proven": False,
        },
        passages,
    )


def preflight() -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    _, manifest, _, dependencies = acquire.preflight()
    registry = json.loads(REGISTRY.read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("OLDER_REVIEW_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("OLDER_REVIEW_REGISTERED_FILE_CHANGED")
    policy = json.loads(POLICY.read_bytes())
    if (
        policy["source_count"] != 7
        or policy["network_requests_allowed"] != 0
        or policy["licensed_report_access_allowed"] is not False
        or policy["market_data_access_allowed"] is not False
        or policy["independent_factual_qa_passed"] is not False
        or policy["first_public_time_certification"] is not False
        or policy["full_research_scale_extraction"] is not False
    ):
        raise ValueError("OLDER_REVIEW_POLICY_INVALID")
    for name, digest in policy["private_inputs"].items():
        if sec.file_sha(PRIVATE / name) != digest:
            raise ValueError("OLDER_REVIEW_PRIVATE_INPUT_CHANGED")
    for name, digest in policy["dependency_sha256"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("OLDER_REVIEW_DEPENDENCY_CHANGED")
        dependencies.append(name)
    summary = json.loads((acquire.OUTPUT / "summary.json").read_bytes())
    receipt = json.loads((acquire.OUTPUT / "receipt.json").read_bytes())
    if (
        summary["status"] != "COMPLETED_SOURCE_VALIDATION_ONLY"
        or summary["validated_sources"] != 7
        or receipt["summary_sha256"] != sec.file_sha(acquire.OUTPUT / "summary.json")
        or receipt["source_manifest_sha256"] != sec.file_sha(acquire.SOURCE)
    ):
        raise ValueError("OLDER_REVIEW_ACQUISITION_NOT_COMPLETE")
    return manifest, summary, [*dependencies, *REGISTERED]


def run() -> dict[str, Any]:
    manifest, acquisition, dependencies = preflight()
    acquire.guard(dependencies)
    sys.addaudithook(
        lambda event, args: (
            (_ for _ in ()).throw(RuntimeError("OLDER_REVIEW_NETWORK_DENIED"))
            if event.startswith(("socket.", "http.client."))
            else None
        )
    )
    sources, passages = [], []
    for item in acquisition["sources"]:
        number = item["entry_index"]
        entry = manifest["entries"][number - 1]
        if len(item["attempts"]) != 1 or item["status"] != "COMPLETED_SOURCE_VALIDATION_ONLY":
            raise ValueError("OLDER_REVIEW_SOURCE_STATE_INVALID")
        attempt = item["attempts"][0]
        if attempt["outcome"] != "SOURCE_VALIDATED" or attempt["url"] != entry["url"]:
            raise ValueError("OLDER_REVIEW_SOURCE_IDENTITY_MISMATCH")
        raw = sec.Cache(acquire.OUTPUT / f"source-{number:02}").read(attempt["sha256"])
        source, rows = inspect_source(entry, raw)
        if len(raw) != attempt["bytes"] or source["container_validation"] != attempt["validation"]:
            raise ValueError("OLDER_REVIEW_SOURCE_REPLAY_MISMATCH")
        sources.append(source)
        passages.extend(rows)
    if len(sources) != 7 or len({row["accession"] for row in sources}) != 7:
        raise ValueError("OLDER_REVIEW_SOURCE_COUNT_INVALID")
    categories = Counter(row["category"] for row in passages)
    rendering = Counter(
        item["render_status"] for source in sources for item in source["components"]
    )
    result = {
        "version": "repurchase-older-leads-review-v1",
        "status": "SOURCE_PASSAGES_READY_FOR_TARGETED_DEVELOPMENT_REVIEW",
        "sources": sources,
        "source_count": len(sources),
        "components": sum(len(source["components"]) for source in sources),
        "render_status_counts": dict(rendering),
        "keyword_passages": len(passages),
        "provisional_category_counts": dict(categories),
        "unsupported_container_blocks": sum(
            len(s["unsupported_container_blocks"]) for s in sources
        ),
        "source_contents_are_independent_gold": False,
        "first_public_times_certified": 0,
        "research_qualifying_events_added": 0,
        "new_HTTP_requests": 0,
        "licensed_report_accesses": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
        "firewall_counter_scope": "This SEC-only review; the separate owner-run pilot is excluded.",
    }
    OUTPUT.mkdir(exist_ok=True)
    base.immutable(OUTPUT / "summary.json", result)
    base.immutable(OUTPUT / "passages.json", {"passages": passages})
    base.immutable(
        OUTPUT / "receipt.json",
        {
            "summary_sha256": sec.file_sha(OUTPUT / "summary.json"),
            "passages_sha256": sec.file_sha(OUTPUT / "passages.json"),
            "acquisition_receipt_sha256": sec.file_sha(acquire.OUTPUT / "receipt.json"),
            "registry_sha256": sec.file_sha(REGISTRY),
        },
    )
    return result


if __name__ == "__main__":
    try:
        result = run()
        print(json.dumps({key: value for key, value in result.items() if key != "sources"}))
    except Exception as error:
        print(json.dumps({"status": "OLDER_REVIEW_STOPPED", "reason": base.safe_reason(error)}))
        raise SystemExit(2) from None
