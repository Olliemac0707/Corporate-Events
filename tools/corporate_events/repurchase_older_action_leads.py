"""Find SEC metadata leads for unresolved buyback references using cached indexes only."""

from __future__ import annotations

import calendar
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sec_timing_diagnostics as base  # noqa: E402

sec = base.sec
ROOT, PRIVATE, PROTOCOL = base.ROOT, base.PRIVATE, base.PROTOCOL
OUTPUT = PRIVATE / "repurchase-older-action-leads-v1"
PILOT = PRIVATE / "exploratory-repurchase-pilot-v1"
METADATA = PRIVATE / "snapshots/sec-index-metadata-v1-cached-completion-20261108T181347Z"
DISCOVERY = PRIVATE / "repurchase-discovery-v1"
POLICY = PROTOCOL / "repurchase-older-action-leads-policy-v1.json"
REGISTRY = PROTOCOL / "repurchase-older-action-leads-extension-v1.json"
REGISTERED = {
    "tools/corporate_events/repurchase_older_action_leads.py",
    "tests/older_action_leads/test_older_action_leads.py",
    "protocols/corporate-event-alpha-v1/repurchase-older-action-leads-policy-v1.json",
}
ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")


def validate_policy(policy: dict[str, Any]) -> None:
    statuses = {
        "OLDER_AUTHORIZATION_ORIGINAL_DISCLOSURE_UNRESOLVED",
        "EXPLICIT_EARLIER_ANNOUNCEMENT_CONTEXT",
        "CURRENT_RELEASE_SCOPE_UNRESOLVED",
    }
    anchors = [
        "stated_announcement_date",
        "stated_announcement_month",
        "approval_date",
        "approval_month",
    ]
    window = policy["window"]
    if (
        set(policy["eligible_resolution_statuses"]) != statuses
        or policy["expected_action_records"] != 8
        or policy["anchor_priority"] != anchors
        or policy["forms"] != ["8-K", "8-K/A"]
        or window["days_before_anchor_start"] != 7
        or window["days_after_anchor_end"] != 30
        or window["end_capped_at_later_source_filing_date"] is not True
        or window["year_not_given"] != "LEAVE_UNRESOLVED_DO_NOT_INFER"
        or policy["new_network_requests_allowed"] != 0
        or policy["market_data_access_allowed"] is not False
        or policy["licensed_report_access_allowed"] is not False
        or policy["full_extraction_authorized"] is not False
    ):
        raise ValueError("OLDER_LEADS_POLICY_SCOPE_INVALID")


def cik_number(value: Any) -> str:
    text = str(value)
    if not text.isascii() or not text.isdigit() or int(text) <= 0:
        raise ValueError("OLDER_LEADS_INVALID_CIK")
    return str(int(text))


def parse_anchor(facts: dict[str, Any]) -> tuple[str, date, date] | None:
    for name in (
        "stated_announcement_date",
        "stated_announcement_month",
        "approval_date",
        "approval_month",
    ):
        value = facts.get(name)
        if not value:
            continue
        if not isinstance(value, str):
            raise ValueError("OLDER_LEADS_INVALID_ANCHOR")
        try:
            if name.endswith("_month"):
                if not re.fullmatch(r"\d{4}-\d{2}", value):
                    raise ValueError
                year, month = (int(part) for part in value.split("-"))
                start = date(year, month, 1)
                end = date(year, month, calendar.monthrange(year, month)[1])
            else:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                    raise ValueError
                start = end = date.fromisoformat(value)
        except (ValueError, OverflowError) as error:
            raise ValueError("OLDER_LEADS_INVALID_ANCHOR") from error
        return name, start, end
    return None


def target_for(action: dict[str, Any]) -> dict[str, Any]:
    key = action["case_key"]
    accession = action["accession"]
    if not isinstance(key, str) or not key or not ACCESSION.fullmatch(accession):
        raise ValueError("OLDER_LEADS_INVALID_CASE_IDENTITY")
    cik = cik_number(action["reporting_filer_cik"])
    target: dict[str, Any] = {
        "case_key": key,
        "source_accession": accession,
        "index_filer_cik": cik,
        "source_filed": action["source_filed"],
        "resolution_status": action["resolution_status"],
        "issuer_role_certified": False,
        "first_public_time_certified": False,
    }
    anchor = parse_anchor(action["facts"])
    if anchor is None:
        return {**target, "search_status": "ANCHOR_YEAR_OR_DATE_UNRESOLVED"}
    kind, start, end = anchor
    try:
        source_date = date.fromisoformat(action["source_filed"])
    except (TypeError, ValueError) as error:
        raise ValueError("OLDER_LEADS_INVALID_SOURCE_DATE") from error
    if end > source_date:
        raise ValueError("OLDER_LEADS_ANCHOR_AFTER_SOURCE")
    window_start = start - timedelta(days=7)
    window_end = min(end + timedelta(days=30), source_date)
    if window_start.year < 2006 or window_end.year > 2015:
        raise ValueError("OLDER_LEADS_OUTSIDE_CACHED_SEARCH_SCOPE")
    return {
        **target,
        "search_status": "READY_FOR_CACHED_METADATA",
        "anchor_kind": kind,
        "anchor_start": start.isoformat(),
        "anchor_end": end.isoformat(),
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
    }


def needed_months(targets: list[dict[str, Any]]) -> list[str]:
    months: set[str] = set()
    for target in targets:
        if target["search_status"] != "READY_FOR_CACHED_METADATA":
            continue
        first = date.fromisoformat(target["window_start"])
        last = date.fromisoformat(target["window_end"])
        cursor = first.replace(day=1)
        while cursor <= last:
            months.add(f"{cursor.year:04d}-{cursor.month:02d}")
            cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
    return sorted(months)


def select(
    target: dict[str, Any], indexes: list[dict[str, Any]], search: list[dict[str, Any]]
) -> dict[str, Any]:
    if target["search_status"] != "READY_FOR_CACHED_METADATA":
        return {**target, "candidates": [], "absence_of_other_disclosure_proven": False}
    matching_hits: dict[tuple[str, str, str], set[str]] = {}
    for row in search:
        accession = row["accession"]
        filed = row["filed"]
        if not ACCESSION.fullmatch(accession) or (
            "8-K" not in row["root_forms"] and row.get("search_form") not in {"8-K", "8-K/A"}
        ):
            raise ValueError("OLDER_LEADS_SEARCH_METADATA_INVALID")
        for raw_cik in row["search_ciks"]:
            matching_hits.setdefault((accession, filed, cik_number(raw_cik)), set()).add(
                row["search_hit_id"]
            )
    candidates: dict[str, dict[str, Any]] = {}
    for row in indexes:
        if (
            row["form"] not in {"8-K", "8-K/A"}
            or cik_number(row["cik"]) != target["index_filer_cik"]
        ):
            continue
        if not target["window_start"] <= row["filed"] <= target["window_end"]:
            continue
        filename = row["filename"]
        if not filename.endswith(".txt"):
            raise ValueError("OLDER_LEADS_INDEX_FILENAME_INVALID")
        accession = filename.rsplit("/", 1)[-1][:-4]
        if not ACCESSION.fullmatch(accession):
            raise ValueError("OLDER_LEADS_INDEX_ACCESSION_INVALID")
        if accession == target["source_accession"]:
            continue
        hits = sorted(
            matching_hits.get((accession, row["filed"], target["index_filer_cik"]), set())
        )
        item = {
            "accession": accession,
            "filing_path": filename,
            "form": row["form"],
            "filed": row["filed"],
            "company_name_as_indexed": row["company"],
            "index_source_sha256": row["index_source_sha256"],
            "cached_keyword_search_hit": bool(hits),
            "cached_search_hit_ids": hits,
            "source_contents_reviewed": False,
            "issuer_role_certified": False,
            "first_public_time_certified": False,
        }
        old = candidates.get(accession)
        if old is not None and old != item:
            raise ValueError("OLDER_LEADS_CONFLICTING_INDEX_METADATA")
        candidates[accession] = item
    ordered = sorted(
        candidates.values(),
        key=lambda item: (not item["cached_keyword_search_hit"], item["filed"], item["accession"]),
    )
    return {
        **target,
        "candidates": ordered,
        "metadata_candidate_count": len(ordered),
        "keyword_matched_count": sum(item["cached_keyword_search_hit"] for item in ordered),
        "absence_of_other_disclosure_proven": False,
    }


def guard() -> None:
    sec.EXTENSION_FILES = (*sec.EXTENSION_FILES, *REGISTERED)
    sec.install_firewall()

    def audit(event: str, args: tuple[Any, ...]) -> None:
        if event.startswith(("socket.", "http.client.")):
            raise RuntimeError("OLDER_LEADS_NETWORK_DENIED")
        if event not in {
            "open",
            "os.listdir",
            "os.scandir",
            "os.mkdir",
            "os.remove",
            "os.rmdir",
            "os.rename",
            "os.replace",
        }:
            return
        paths = args[:2] if event in {"os.rename", "os.replace"} else args[:1]
        for raw in paths:
            if not isinstance(raw, (str, bytes, os.PathLike)):
                continue
            path = Path(os.fsdecode(raw)).resolve()
            if path == PILOT.resolve() or PILOT.resolve() in path.parents:
                raise RuntimeError("OLDER_LEADS_LICENSED_REPORT_ACCESS_DENIED")
            writing = event in {"os.mkdir", "os.remove", "os.rmdir", "os.rename", "os.replace"}
            if event == "open":
                mode = args[1]
                flags = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
                writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or bool(
                    flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
                )
            if (
                writing
                and PRIVATE.resolve() in path.parents
                and path != OUTPUT.resolve()
                and OUTPUT.resolve() not in path.parents
            ):
                raise RuntimeError("OLDER_LEADS_WRITE_OUTSIDE_OUTPUT_DENIED")

    sys.addaudithook(audit)


def run() -> dict[str, Any]:
    preflight = sec.preflight()
    registry = json.loads(REGISTRY.read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("OLDER_LEADS_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("OLDER_LEADS_REGISTERED_FILE_CHANGED")
    policy = json.loads(POLICY.read_bytes())
    validate_policy(policy)
    for name, digest in policy["private_inputs"].items():
        if sec.file_sha(PRIVATE / name) != digest:
            raise ValueError("OLDER_LEADS_INPUT_CHANGED")
    guard()
    actions = [
        json.loads(line)
        for line in (PRIVATE / "repurchase-context-resolution-v1/actions.jsonl")
        .read_bytes()
        .splitlines()
    ]
    statuses = set(policy["eligible_resolution_statuses"])
    targets = [target_for(row) for row in actions if row["resolution_status"] in statuses]
    if len(targets) != policy["expected_action_records"] or len(
        {t["case_key"] for t in targets}
    ) != len(targets):
        raise ValueError("OLDER_LEADS_TARGET_FRAME_MISMATCH")
    months = needed_months(targets)
    audit = json.loads((DISCOVERY / "metadata-manifest-audit-v2.json").read_bytes())
    search: list[dict[str, Any]] = []
    for month in months:
        filename = month + ".json"
        path = DISCOVERY / "months" / filename
        if sec.file_sha(path) != audit["month_file_sha256"][filename]:
            raise ValueError("OLDER_LEADS_SEARCH_MONTH_CHANGED")
        partition = json.loads(path.read_bytes())
        if (
            not partition["complete"]
            or not partition["unique_coverage_equals_exact_total"]
            or f"{partition['year']:04d}-{partition['month']:02d}" != month
        ):
            raise ValueError("OLDER_LEADS_SEARCH_MONTH_INCOMPLETE")
        if len(partition["records"]) != partition["document_hits"]:
            raise ValueError("OLDER_LEADS_SEARCH_MONTH_COUNT_MISMATCH")
        search.extend(partition["records"])
    authority = json.loads((METADATA / "authority-manifest.json").read_bytes())
    sources_path = METADATA / "source-objects.jsonl"
    if sec.file_sha(sources_path) != authority["files"]["source-objects.jsonl"]:
        raise ValueError("OLDER_LEADS_INDEX_AUTHORITY_CHANGED")
    quarters = {(int(month[:4]), (int(month[5:7]) - 1) // 3 + 1) for month in months}
    sources = [
        item
        for item in (json.loads(line) for line in sources_path.read_bytes().splitlines())
        if (item["year"], item["quarter"]) in quarters
    ]
    if {(s["year"], s["quarter"]) for s in sources} != quarters or len(sources) != len(quarters):
        raise ValueError("OLDER_LEADS_INDEX_QUARTERS_INCOMPLETE")
    allowed_ciks = {
        t["index_filer_cik"] for t in targets if t["search_status"] == "READY_FOR_CACHED_METADATA"
    }
    indexes: list[dict[str, Any]] = []
    index_receipts = []
    for source in sorted(sources, key=lambda item: (item["year"], item["quarter"])):
        raw = sec.Cache(PRIVATE).read(source["sha256"])
        payload, encoding = sec.index_payload(raw, source["url"])
        count = 0
        for row in sec.parse_master(payload, encoding):
            count += 1
            if row.form in {"8-K", "8-K/A"} and cik_number(row.cik) in allowed_ciks:
                indexes.append(
                    {
                        "cik": row.cik,
                        "company": row.company_name,
                        "form": row.form,
                        "filed": row.filed,
                        "filename": row.filename,
                        "index_source_sha256": source["sha256"],
                    }
                )
        index_receipts.append(
            {
                "year": source["year"],
                "quarter": source["quarter"],
                "raw_sha256": source["sha256"],
                "rows_scanned": count,
            }
        )
    cases = [select(target, indexes, search) for target in targets]
    result = {
        "version": "repurchase-older-action-leads-v1",
        "status": "CACHED_METADATA_LEADS_NOT_VERIFIED_EVENTS",
        "original_protocol_manifest_sha256": preflight["manifest_sha256"],
        "cases": cases,
        "action_records": len(cases),
        "windows_searched": sum(
            case["search_status"] == "READY_FOR_CACHED_METADATA" for case in cases
        ),
        "unresolved_anchor_cases": sum(
            case["search_status"] != "READY_FOR_CACHED_METADATA" for case in cases
        ),
        "cases_with_leads": sum(bool(case["candidates"]) for case in cases),
        "metadata_candidate_rows": sum(case.get("metadata_candidate_count", 0) for case in cases),
        "keyword_matched_rows": sum(case.get("keyword_matched_count", 0) for case in cases),
        "months_replayed": months,
        "index_sources": index_receipts,
        "new_HTTP_requests": 0,
        "filing_bodies_downloaded": 0,
        "first_public_times_certified": 0,
        "research_qualifying_events_added": 0,
        "licensed_report_accesses": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
        "firewall_counter_scope": "This SEC-only run; the separate owner-run pilot is excluded.",
        "owner_pilot_outcome_exposure": "UNKNOWN_SEPARATE_LOCAL_REPORT_ALREADY_GENERATED",
    }
    OUTPUT.mkdir(exist_ok=True)
    base.immutable(OUTPUT / "summary.json", result)
    base.immutable(
        OUTPUT / "receipt.json",
        {
            "summary_sha256": sec.file_sha(OUTPUT / "summary.json"),
            "registry": registry,
            "private_inputs": policy["private_inputs"],
        },
    )
    return result


if __name__ == "__main__":
    try:
        result = run()
        print(json.dumps({k: v for k, v in result.items() if k not in {"cases", "index_sources"}}))
    except Exception as error:
        print(json.dumps({"status": "OLDER_LEADS_STOPPED", "reason": base.safe_reason(error)}))
        raise SystemExit(2) from None
