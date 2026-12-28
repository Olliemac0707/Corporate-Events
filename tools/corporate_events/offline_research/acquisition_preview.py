"""Offline continuation manifest from pinned frame rows and existing acquisition receipts."""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from statistics import median
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from tools.corporate_events.offline_research.sec_frame import (  # noqa: E402
    PRIVATE,
    digest_file,
    write_fixed,
)

PER_OBJECT_CAP = 8 * 1024**2  # Existing bounded pilot cap, used for estimates only.


def object_hash(root: Path, attempt: dict[str, Any]) -> str:
    digest = attempt.get("sha256")
    if not isinstance(digest, str) or len(digest) != 64 or set(digest) - set("0123456789abcdef"):
        raise ValueError("Invalid existing object digest")
    locator = f"objects/sha256/{digest[:2]}/{digest}"
    if attempt.get("locator") != locator:
        raise ValueError("Attempt points outside the canonical cache")
    path = root / locator
    if path.stat().st_size != attempt["bytes"] or digest_file(path) != digest:
        raise ValueError("Existing cache object failed byte verification")
    return digest


def resume_rows(
    items: list[dict[str, Any]],
    receipts: Iterable[tuple[Path, dict[str, Any]]],
    scheduler_attempts: dict[str, int],
) -> list[dict[str, Any]]:
    """Index exact submission URLs and require verified bytes for cache reuse."""
    by_url = {r["url"] for r in items if r["url"] is not None}
    if len(by_url) != sum(r["url"] is not None for r in items):
        raise ValueError("Duplicate selected submission URL")
    found: dict[str, list[tuple[Path, dict[str, Any], dict[str, Any]]]] = {}
    for path, state in receipts:
        for attempt in state.get("attempts", []):
            url = attempt.get("url")
            if url in by_url:
                found.setdefault(url, []).append((path, state, attempt))
    result = []
    for item in items:
        url = item["url"]
        accession = item["accession"]
        versions = set()
        bad = False
        reasons = []
        attempts = found.get(url, [])
        for path, state, attempt in attempts:
            reasons.append(
                {
                    "state_sha256": digest_file(path),
                    "attempt_status": attempt.get("outcome"),
                    "stop_reason": state.get("stop_reason"),
                    "body_bytes": attempt.get("bytes"),
                }
            )
            if (
                state.get("status") == "COMPLETED_SOURCE_VALIDATION_ONLY"
                and attempt.get("outcome") == "SOURCE_VALIDATED"
                and attempt.get("validation", {}).get("accession") == accession
            ):
                try:
                    versions.add(object_hash(path.parent, attempt))
                except (OSError, ValueError):
                    bad = True
        prior = scheduler_attempts.get(url, 0)
        if url is None:
            status = "UNRESOLVED_ACCESSION_METADATA"
        elif bad or len(versions) > 1:
            status = "UNRESOLVED_CACHE_VERSION"
        elif len(versions) == 1:
            status = "VERIFIED_CACHE_REUSE"
        elif prior or attempts:
            status = "PRIOR_FAILURE_OR_UNRECONCILED_ATTEMPT"
        else:
            status = "PENDING_NO_MATCH_FOUND_IN_CHECKED_RECEIPTS"
        result.append(
            {
                "accession": accession,
                "url": url,
                "status": status,
                "scheduler_attempts_before": prior,
                "receipt_attempts_observed": len(attempts),
                "receipt_bytes_observed": sum(
                    int(a["bytes"]) for _, _, a in attempts if a.get("bytes") is not None
                ),
                "prior_receipts": reasons,
                "verified_object_hashes": sorted(versions),
                "new_requests_authorized": 0,
                "new_bytes_authorized": 0,
            }
        )
    return result


def main() -> None:
    if sys.argv[1:]:
        raise ValueError("The preview uses fixed private inputs")
    root = PRIVATE / "december-reconciliation-v1/session-08/development-frame"
    path = root / "selection.json"
    selection = json.loads(path.read_bytes())
    historical = PRIVATE / "repurchase-development-sample-3/acquired"
    receipts = [(p, json.loads(p.read_bytes())) for p in sorted(historical.glob("*/state.json"))]
    scheduler = PRIVATE / "scheduler-state.json"
    scheduler_data = scheduler.read_bytes()
    state = json.loads(scheduler_data)
    items = resume_rows(selection["selected"], receipts, state.get("attempts_by_url", {}))
    status_counts = Counter(r["status"] for r in items)
    pending = status_counts["PENDING_NO_MATCH_FOUND_IN_CHECKED_RECEIPTS"]
    sizes = sorted(
        a["bytes"]
        for _, r in receipts
        for a in r["attempts"]
        if a.get("outcome") == "SOURCE_VALIDATED"
    )
    report: dict[str, Any] = {
        "status": "OFFLINE_PREVIEW_INACTIVE",
        "selection_sha256": digest_file(path),
        "scheduler_state_sha256": hashlib.sha256(scheduler_data).hexdigest(),
        "scheduler_blocked": bool(state.get("blocked_reason")),
        "status_counts": dict(status_counts),
        "receipts_checked": len(receipts),
        "receipt_coverage": "Latest bounded development sample and current scheduler only",
        "resume_rows": items,
        "estimate": {
            "pending_first_pass_requests_if_later_authorized": pending,
            "approved_requests": 0,
            "approved_bytes": 0,
            "pilot_body_cap_bytes": PER_OBJECT_CAP,
            "max_pending_body_bytes_one_attempt_each": pending * PER_OBJECT_CAP,
            "prior_targeted_complete_size_count": len(sizes),
            "prior_targeted_median_bytes": int(median(sizes)),
            "prior_targeted_p90_bytes": sizes[(9 * len(sizes) - 1) // 10],
            "median_based_bytes_illustration": pending * int(median(sizes)),
            "p90_based_bytes_illustration": pending * sizes[(9 * len(sizes) - 1) // 10],
            "minimum_first_pass_spacing_seconds_at_two_rps": max(0, pending - 1) / 2,
        },
    }
    binding = hashlib.sha256(
        (
            report["scheduler_state_sha256"]
            + report["selection_sha256"]
            + json.dumps(
                report["resume_rows"],
                sort_keys=True,
            )
        ).encode()
    ).hexdigest()
    write_fixed(root / f"acquisition-preview-{binding[:16]}.json", report)
    print(json.dumps(report["estimate"], sort_keys=True))
    print("Dispositions", dict(status_counts))


if __name__ == "__main__":
    main()
