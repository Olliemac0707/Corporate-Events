"""Select a small, reproducible second wave from cached SEC metadata only."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repurchase_older_action_leads as leads  # noqa: E402
import sec_timing_diagnostics as base  # noqa: E402

sec = base.sec
ROOT, PRIVATE, PROTOCOL = base.ROOT, base.PRIVATE, base.PROTOCOL
OUTPUT = PRIVATE / "repurchase-wave2-selection-v2"
DISCOVERY = PRIVATE / "repurchase-discovery-v1"
METADATA = PRIVATE / "snapshots/sec-index-metadata-v1-cached-completion-20261108T181347Z"
POLICY = PROTOCOL / "repurchase-wave2-selection-policy-v2.json"
REGISTRY = PROTOCOL / "repurchase-wave2-selection-extension-v2.json"
PREVIOUS_REGISTRY = PROTOCOL / "repurchase-older-action-leads-extension-v1.json"
REGISTERED = {
    "tools/corporate_events/repurchase_wave2_selection_v2.py",
    "tests/older_action_leads/test_wave2_selection_v2.py",
    "protocols/corporate-event-alpha-v1/repurchase-wave2-selection-policy-v2.json",
}
SEED = "repurchase-development-wave2-v1"
YEARS = list(range(2006, 2016))


def rank(year: int, accession: str) -> str:
    return hashlib.sha256(f"{SEED}|{year}|{accession}".encode()).hexdigest()


def accession_from_url(url: str) -> str | None:
    match = re.search(r"/([0-9]{10}-[0-9]{2}-[0-9]{6})\.txt$", url)
    return match[1] if match else None


def prior_accessions(inputs: dict[str, Any]) -> set[str]:
    result = {row["accession"] for row in inputs["initial"]["entries"]}
    for name in ("older", "api", "prior"):
        result.update(row["accession"] for row in inputs[name]["entries"])
    for row in inputs["development"]["objects"]:
        accession = accession_from_url(row["url"])
        if accession:
            result.add(accession)
    if any(not leads.ACCESSION.fullmatch(acc) for acc in result):
        raise ValueError("WAVE2_INVALID_PRIOR_ACCESSION")
    return result


def validate_partition(partition: dict[str, Any], year: int, month: int, legacy: set[str]) -> None:
    filename = f"{year:04d}-{month:02d}.json"
    records = partition["records"]
    if (
        partition["complete"] is not True
        or (partition["year"], partition["month"]) != (year, month)
        or len(records) != partition["document_hits"]
        or len({row["search_hit_id"] for row in records}) != len(records)
    ):
        raise ValueError("WAVE2_SEARCH_MONTH_INCOMPLETE")
    if filename in legacy:
        pages = partition.get("raw_page_sha256")
        if (
            not isinstance(pages, list)
            or not pages
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                for value in pages
            )
        ):
            raise ValueError("WAVE2_LEGACY_MONTH_PROOF_INVALID")
    elif partition.get("unique_coverage_equals_exact_total") is not True:
        raise ValueError("WAVE2_SEARCH_MONTH_INCOMPLETE")


def choose(candidates: dict[str, list[dict[str, Any]]], excluded: set[str]) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = {year: [] for year in YEARS}
    for accession, records in candidates.items():
        if accession in excluded:
            continue
        identities: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for row in records:
            key = (
                row["index_filename"],
                row["cik_from_historical_index"],
                row["filed"],
                row["form"],
            )
            old = identities.get(key)
            if old is not None and old != row:
                raise ValueError("WAVE2_CONFLICTING_INDEX_RECORD")
            identities[key] = row
        if len(identities) != 1:
            continue
        row = next(iter(identities.values()))
        year = int(row["filed"][:4])
        if year not in grouped:
            raise ValueError("WAVE2_YEAR_OUTSIDE_SCOPE")
        grouped[year].append({**row, "selection_rank": rank(year, accession)})
    selected = []
    for year in YEARS:
        choices = sorted(grouped[year], key=lambda row: (row["selection_rank"], row["accession"]))
        if len(choices) < 2:
            raise ValueError("WAVE2_INSUFFICIENT_RECONCILED_CANDIDATES")
        selected.extend(choices[:2])
    if len(selected) != 20 or len({row["accession"] for row in selected}) != 20:
        raise ValueError("WAVE2_SELECTION_COUNT_INVALID")
    return selected


def preflight() -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    sec.preflight()
    registry = json.loads(REGISTRY.read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("WAVE2_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("WAVE2_REGISTERED_FILE_CHANGED")
    policy = json.loads(POLICY.read_bytes())
    if (
        policy["years"] != YEARS
        or policy["candidates_per_year"] != 2
        or policy["total_sources"] != 20
        or policy["forms"] != ["8-K", "8-K/A"]
        or policy["seed"] != SEED
        or policy["audited_legacy_months"] != ["2006-01.json", "2006-02.json"]
        or policy["network_requests_allowed"] != 0
        or policy["market_data_access_allowed"] is not False
        or policy["licensed_report_access_allowed"] is not False
        or policy["full_research_scale_extraction"] is not False
    ):
        raise ValueError("WAVE2_POLICY_SCOPE_INVALID")
    if sec.file_sha(PREVIOUS_REGISTRY) != policy["existing_offline_guard_extension_sha256"]:
        raise ValueError("WAVE2_GUARD_REGISTRY_CHANGED")
    previous = json.loads(PREVIOUS_REGISTRY.read_bytes())
    for name, digest in previous["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("WAVE2_GUARD_DEPENDENCY_CHANGED")
    for name, digest in policy["private_inputs"].items():
        if sec.file_sha(PRIVATE / name) != digest:
            raise ValueError("WAVE2_PRIVATE_INPUT_CHANGED")
    return policy, registry, list(previous["files"])


def run() -> dict[str, Any]:
    policy, registry, dependencies = preflight()
    sec.EXTENSION_FILES = (*sec.EXTENSION_FILES, *REGISTERED, *dependencies)
    leads.OUTPUT = OUTPUT
    leads.guard()
    paths = {
        "initial": "repurchase-discovery-v1/bounded-source-manifest.json",
        "development": "parser-qa-v1/runs/development-acquisition-v1/acquisition-manifest.json",
        "older": "repurchase-older-leads-source-manifest-v1.json",
        "api": "repurchase-api-march-source-manifest-v1.json",
        "prior": "prior-eight-k-source-manifest-v1.json",
    }
    excluded = prior_accessions(
        {name: json.loads((PRIVATE / path).read_bytes()) for name, path in paths.items()}
    )
    audit = json.loads((DISCOVERY / "metadata-manifest-audit-v2.json").read_bytes())
    hits: dict[tuple[str, str], dict[str, set[str]]] = {}
    for year in YEARS:
        for month in range(1, 13):
            filename = f"{year:04d}-{month:02d}.json"
            path = DISCOVERY / "months" / filename
            if sec.file_sha(path) != audit["month_file_sha256"][filename]:
                raise ValueError("WAVE2_SEARCH_MONTH_CHANGED")
            partition = json.loads(path.read_bytes())
            validate_partition(partition, year, month, set(policy["audited_legacy_months"]))
            for row in partition["records"]:
                acc, filed = row["accession"], row["filed"]
                if not leads.ACCESSION.fullmatch(acc) or not filed.startswith(
                    f"{year:04d}-{month:02d}-"
                ):
                    raise ValueError("WAVE2_SEARCH_RECORD_INVALID")
                if acc in excluded:
                    continue
                for value in row["search_ciks"]:
                    cik = str(value)
                    if not cik.isascii() or not cik.isdigit() or int(cik) <= 0:
                        continue
                    hits.setdefault((acc, filed), {}).setdefault(str(int(cik)), set()).add(
                        row["search_hit_id"]
                    )
    authority = json.loads((METADATA / "authority-manifest.json").read_bytes())
    objects = METADATA / "source-objects.jsonl"
    if sec.file_sha(objects) != authority["files"]["source-objects.jsonl"]:
        raise ValueError("WAVE2_INDEX_AUTHORITY_CHANGED")
    sources = [json.loads(line) for line in objects.read_bytes().splitlines()]
    sources = [source for source in sources if source["year"] in YEARS]
    required = {(year, quarter) for year in YEARS for quarter in range(1, 5)}
    if len(sources) != 40 or {(s["year"], s["quarter"]) for s in sources} != required:
        raise ValueError("WAVE2_INDEX_QUARTERS_INCOMPLETE")
    candidates: dict[str, list[dict[str, Any]]] = {}
    counts: Counter[str] = Counter()
    for source in sorted(sources, key=lambda row: (row["year"], row["quarter"])):
        raw = sec.Cache(PRIVATE).read(source["sha256"])
        payload, encoding = sec.index_payload(raw, source["url"])
        for row in sec.parse_master(payload, encoding):
            if row.form not in {"8-K", "8-K/A"} or not row.filename.endswith(".txt"):
                continue
            accession = row.filename.rsplit("/", 1)[-1][:-4]
            if accession in excluded or not leads.ACCESSION.fullmatch(accession):
                continue
            matched = hits.get((accession, row.filed))
            if not matched:
                continue
            cik = leads.cik_number(row.cik)
            hit_ids = matched.get(cik)
            if not hit_ids:
                continue
            if (
                int(row.filed[:4]) != source["year"]
                or (int(row.filed[5:7]) - 1) // 3 + 1 != source["quarter"]
            ):
                counts["outside_source_quarter_excluded"] += 1
                continue
            item = {
                "accession": accession,
                "index_filename": row.filename,
                "cik_from_historical_index": cik,
                "company_name_as_indexed": row.company_name,
                "form": row.form,
                "filed": row.filed,
                "index_raw_sha256": source["sha256"],
                "index_url": source["url"],
                "search_hit_ids": sorted(hit_ids),
                "source_url": "https://www.sec.gov/Archives/" + row.filename,
                "issuer_identity_certified": False,
                "first_public_time_certified": False,
                "research_qualifying": False,
            }
            candidates.setdefault(accession, []).append(item)
    selected = choose(candidates, excluded)
    result = {
        "version": "repurchase-wave2-selection-v2",
        "status": "TWENTY_SOURCE_METADATA_LEADS_NOT_CERTIFIED_EVENTS",
        "entries": selected,
        "selected_sources": len(selected),
        "selected_by_year": dict(Counter(row["filed"][:4] for row in selected)),
        "reconciled_candidate_accessions": len(candidates),
        "previous_accessions_excluded": len(excluded),
        "outside_source_quarter_excluded": counts["outside_source_quarter_excluded"],
        "monthly_partitions_replayed": 120,
        "quarterly_indexes_replayed": 40,
        "new_HTTP_requests": 0,
        "filing_bodies_downloaded": 0,
        "first_public_times_certified": 0,
        "research_qualifying_events_added": 0,
        "licensed_report_accesses": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
        "firewall_counter_scope": "This SEC-only selection; separate owner-run pilot excluded.",
        "owner_pilot_outcome_exposure": "UNKNOWN_SEPARATE_LOCAL_REPORT_ALREADY_GENERATED",
    }
    OUTPUT.mkdir(exist_ok=True)
    base.immutable(OUTPUT / "manifest.json", result)
    base.immutable(
        OUTPUT / "receipt.json",
        {
            "manifest_sha256": sec.file_sha(OUTPUT / "manifest.json"),
            "registry": registry,
            "private_inputs": policy["private_inputs"],
        },
    )
    return result


if __name__ == "__main__":
    try:
        result = run()
        print(json.dumps({key: value for key, value in result.items() if key != "entries"}))
    except Exception as error:
        print(json.dumps({"status": "WAVE2_SELECTION_STOPPED", "reason": base.safe_reason(error)}))
        raise SystemExit(2) from None
