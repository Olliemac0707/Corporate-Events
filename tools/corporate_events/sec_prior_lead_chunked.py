"""Prepare one separately authorized bounded request for a stopped SEC lead."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import ssl
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sec_document_client as documents  # noqa: E402
import sec_prior_lead_acquisition as prior  # noqa: E402
import sec_timing_diagnostics as base  # noqa: E402
import sec_two_archive_ranges as ranges  # noqa: E402

sec = prior.sec
ROOT, PRIVATE, PROTOCOL = prior.ROOT, prior.PRIVATE, prior.PROTOCOL
OUTPUT = PRIVATE / "prior-eight-k-chunked-retry-v2"
TARGET = "https://www.sec.gov/Archives/edgar/data/896985/0001104659-08-047772.txt"
CAP = 8_388_608
REGISTERED = {
    "tools/corporate_events/sec_prior_lead_chunked.py",
    "tests/test_sec_prior_lead_chunked.py",
    "protocols/corporate-event-alpha-v1/sec-prior-lead-chunked-policy-v2.json",
}


def checked_headers(status: int, pairs: list[tuple[str, str]]) -> int | None:
    critical = {"content-length", "transfer-encoding", "content-encoding", "content-type"}
    names = [k.lower() for k, _ in pairs if k.lower() in critical]
    if len(names) != len(set(names)):
        raise ValueError("LEAD_CHUNKED_DUPLICATE_HEADERS")
    if status != 200:
        raise ValueError(f"LEAD_CHUNKED_HTTP_{status}_STOP")
    headers = {k.lower(): v.strip() for k, v in pairs}
    if headers.get("content-encoding", "identity").lower() != "identity" or headers.get(
        "content-type", ""
    ).split(";", 1)[0].strip().lower() not in {"text/plain", "application/octet-stream"}:
        raise ValueError("LEAD_CHUNKED_MEDIA_OR_ENCODING_INVALID")
    transfer, length = headers.get("transfer-encoding"), headers.get("content-length")
    if transfer is not None:
        if transfer.lower() != "chunked" or length is not None:
            raise ValueError("LEAD_CHUNKED_TRANSFER_ENCODING_INVALID")
        return None
    if length is None or not re.fullmatch(r"[0-9]{1,7}", length) or not 0 < int(length) <= CAP:
        raise ValueError("LEAD_CHUNKED_CONTENT_LENGTH_INVALID")
    return int(length)


class Ledger(prior.Ledger):
    def __init__(self, root: Path, binding: str) -> None:
        super().__init__(root, binding)
        if (
            len(self.state["attempts"]) > 1
            or any(a["url"] != TARGET for a in self.state["attempts"])
            or self.state["received_body_bytes"] > CAP
        ):
            raise ValueError("LEAD_CHUNKED_LEDGER_INVARIANT_FAILURE")

    def reserve(self, url: str) -> None:
        if url != TARGET or self.state["attempts"]:
            raise ValueError("LEAD_CHUNKED_ATTEMPT_FORBIDDEN")
        super().reserve(url)

    def charge(self, count: int) -> None:
        if type(count) is not int or count < 0 or self.state["received_body_bytes"] + count > CAP:
            raise ValueError("LEAD_CHUNKED_BYTE_CAP_VIOLATION")
        super().charge(count)


def persist_read(ledger: Ledger, out: Any, block: bytes) -> None:
    try:
        ledger.charge(len(block))
    except Exception as error:
        incident = {
            "bytes_read_but_not_written_in_this_block": len(block),
            "in_memory_body_bytes_at_failure": ledger.state["received_body_bytes"],
            "ledger_error_type": type(error).__name__,
            "original_state_and_pending_preserved": True,
        }
        with suppress(Exception):
            sec.write_new(
                ledger.root / "uncommitted-body-read-incident.json", base.canonical(incident)
            )
        raise ValueError("LEAD_CHUNKED_LEDGER_CHARGE_FAILED") from error
    out.write(block)


def receive(
    entry: dict[str, Any],
    agent: str,
    ledger: Ledger,
    context: ssl.SSLContext,
    factory: Any = http.client.HTTPSConnection,
) -> None:
    attempt = ledger.state["attempts"][-1]
    if (
        entry["url"] != TARGET
        or attempt["url"] != TARGET
        or attempt["outcome"] != "RESERVED"
        or attempt["status"] is not None
        or not context.check_hostname
        or context.verify_mode != ssl.CERT_REQUIRED
    ):
        raise ValueError("LEAD_CHUNKED_UNRESERVED_OR_UNVERIFIED_TRANSPORT")
    documents.validate_url(TARGET, {TARGET})
    path = ledger.root / "response-01.part"
    token = sec.NETWORK_HOST.set("www.sec.gov")
    connection = None
    try:
        connection = factory("www.sec.gov", 443, timeout=30, context=context)
        connection.request(
            "GET",
            urlsplit(TARGET).path,
            headers={
                "User-Agent": agent,
                "Accept": "text/plain,application/octet-stream",
                "Accept-Encoding": "identity",
                "Connection": "close",
            },
        )
        response = connection.getresponse()
        pairs = response.getheaders()
        attempt["status"] = response.status
        allowed = {
            "content-length",
            "content-type",
            "content-encoding",
            "transfer-encoding",
            "date",
            "retry-after",
        }
        attempt["headers"] = {k.lower(): v for k, v in pairs if k.lower() in allowed}
        ledger.save()
        length = checked_headers(response.status, pairs)
        with path.open("xb") as out:
            while not response.isclosed():
                remaining = CAP - ledger.state["received_body_bytes"]
                if length is not None:
                    remaining = min(remaining, length - ledger.state["received_body_bytes"])
                if remaining <= 0:
                    raise ValueError("LEAD_CHUNKED_BODY_CAP_OR_TERMINATOR_UNVERIFIED")
                count = min(65536, remaining)
                try:
                    block = response.read(count)
                except http.client.IncompleteRead as error:
                    if len(error.partial) > count:
                        raise ValueError("LEAD_CHUNKED_OVERSIZE_READ") from None
                    persist_read(ledger, out, error.partial)
                    out.flush()
                    os.fsync(out.fileno())
                    raise ValueError("LEAD_CHUNKED_PARTIAL_RESPONSE_STOP") from None
                if len(block) > count:
                    raise ValueError("LEAD_CHUNKED_OVERSIZE_READ")
                if not block and not response.isclosed():
                    raise ValueError("LEAD_CHUNKED_TRUNCATED_RESPONSE")
                if block:
                    persist_read(ledger, out, block)
            out.flush()
            os.fsync(out.fileno())
        if length is not None and ledger.state["received_body_bytes"] != length:
            raise ValueError("LEAD_CHUNKED_CONTENT_LENGTH_MISMATCH")
        raw = path.read_bytes()
        proof = prior.check_submission(raw, entry)
        cached = sec.Cache(ledger.root).store(TARGET, raw, "text/plain")
        path.unlink()
        attempt.update(
            outcome="SOURCE_VALIDATED",
            sha256=cached["sha256"],
            locator=cached["object_locator"],
            validation=proof,
        )
        ledger.save()
    finally:
        if connection is not None:
            connection.close()
        sec.NETWORK_HOST.reset(token)


def scheduler_difference(snapshot: dict[str, int], current: dict[str, int]) -> int:
    if set(current) - set(snapshot) or set(snapshot) - set(current):
        raise ValueError("LEAD_CHUNKED_PRIOR_ATTEMPTS_CHANGED")
    if any(current[k] != v for k, v in snapshot.items() if k != TARGET):
        raise ValueError("LEAD_CHUNKED_PRIOR_ATTEMPTS_CHANGED")
    difference = current.get(TARGET, 0) - snapshot.get(TARGET, 0)
    if snapshot.get(TARGET, 0) != 1 or difference not in {0, 1}:
        raise ValueError("LEAD_CHUNKED_ATTEMPT_LIMIT_CHANGED")
    return difference


def replay_original_sources(
    attempts: list[dict[str, Any]], entries: list[dict[str, Any]], cache: Any
) -> int:
    if len(attempts) != 3 or len(entries) != 3:
        raise ValueError("LEAD_CHUNKED_ORIGINAL_SOURCE_COUNT_INVALID")
    for attempt, entry in zip(attempts[:2], entries[:2], strict=True):
        if attempt["outcome"] != "SOURCE_VALIDATED" or attempt["url"] != entry["url"]:
            raise ValueError("LEAD_CHUNKED_ORIGINAL_SOURCE_NOT_VALIDATED")
        raw = cache.read(attempt["sha256"])
        if (
            len(raw) != attempt["bytes"]
            or prior.check_submission(raw, entry) != attempt["validation"]
        ):
            raise ValueError("LEAD_CHUNKED_ORIGINAL_SOURCE_REPLAY_FAILURE")
    return 2


def preflight() -> tuple[dict[str, Any], str, int]:
    sec.preflight()
    registry = json.loads((PROTOCOL / "sec-prior-lead-chunked-extension-v2.json").read_bytes())
    if set(registry["files"]) != REGISTERED:
        raise ValueError("LEAD_CHUNKED_REGISTRY_SCOPE_INVALID")
    for name, digest in registry["files"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("LEAD_CHUNKED_REGISTERED_FILE_CHANGED")
    policy = json.loads((PROTOCOL / "sec-prior-lead-chunked-policy-v2.json").read_bytes())
    if (policy["target"], policy["request_cap"], policy["body_byte_cap"]) != (TARGET, 1, CAP):
        raise ValueError("LEAD_CHUNKED_POLICY_SCOPE_CHANGED")
    for name, digest in policy["private_inputs"].items():
        if ranges.sha_file(PRIVATE / name) != digest:
            raise ValueError("LEAD_CHUNKED_PINNED_INPUT_CHANGED")
    for name, digest in policy["dependencies"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("LEAD_CHUNKED_DEPENDENCY_CHANGED")
    old_policy = json.loads((PROTOCOL / "sec-prior-lead-acquisition-policy-v1.json").read_bytes())
    for name, digest in old_policy["private_inputs"].items():
        if ranges.sha_file(PRIVATE / name) != digest:
            raise ValueError("LEAD_CHUNKED_PREVIOUS_INPUT_CHANGED")
    for name, digest in old_policy["dependencies"].items():
        if sec.file_sha(ROOT / name) != digest:
            raise ValueError("LEAD_CHUNKED_PREVIOUS_DEPENDENCY_CHANGED")
    plan = json.loads((PRIVATE / "prior-eight-k-source-manifest-v1.json").read_bytes())
    prior.validate_manifest(plan["entries"])
    state = json.loads((PRIVATE / "prior-eight-k-acquisition-v1/state.json").read_bytes())
    replay_original_sources(
        state["attempts"], plan["entries"], sec.Cache(PRIVATE / "prior-eight-k-acquisition-v1")
    )
    attempt = state["attempts"][-1]
    if (
        state["status"] != "STOPPED"
        or state["stop_reason"] != "PRIOR_SOURCE_CONTENT_LENGTH_INVALID"
        or len(state["attempts"]) != 3
        or attempt["url"] != TARGET
        or attempt["status"] != 200
        or attempt["bytes"] != 0
        or attempt["headers"].get("transfer-encoding") != "chunked"
        or "content-length" in attempt["headers"]
    ):
        raise ValueError("LEAD_CHUNKED_ORIGINAL_STOP_MISMATCH")
    snapshot = json.loads((PRIVATE / "prior-eight-k-post-attempts-v1.json").read_bytes())
    current = json.loads((PRIVATE / "scheduler-state.json").read_bytes())["attempts_by_url"]
    delta = scheduler_difference(snapshot, current)
    return (
        {"entry": plan["entries"][2], "policy": policy, "registry": registry},
        (sec.sha(base.canonical(registry))),
        delta,
    )


def run(command: str) -> dict[str, Any]:
    plan, binding, delta = preflight()
    if command == "validate":
        sec.private_contact(ROOT)
        return {
            "status": "OFFLINE_READY_AWAITING_EXPLICIT_APPROVAL",
            "request_cap": 1,
            "body_byte_cap": CAP,
            "contact_configured": True,
            "network_requests": 0,
            "previous_sources_replayed": 2,
            "registry_binding": binding,
        }
    auth = PRIVATE / "prior-eight-k-chunked-authorization-v2.json"
    if not auth.exists():
        raise ValueError("LEAD_CHUNKED_EXPLICIT_APPROVAL_REQUIRED")
    approval = json.loads(auth.read_bytes())
    if (
        approval.get("approved") is not True
        or approval.get("registry_binding") != binding
        or approval.get("scope") != "ONE_MOTHERS_WORK_EIGHT_K_REQUEST_ONLY"
        or not approval.get("verbatim_user_approval")
    ):
        raise ValueError("LEAD_CHUNKED_EXPLICIT_APPROVAL_REQUIRED")
    ledger_binding = sec.sha(base.canonical({"registry": binding, "approval": approval}))
    context, agent = None, None
    if command == "acquire":
        agent = (
            "CorporateEventAlphaResearch/prior-eight-k-chunked-v2 ("
            + sec.private_contact(ROOT)
            + ")"
        )
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    sec.EXTENSION_FILES = (*sec.EXTENSION_FILES, *REGISTERED, *plan["policy"]["dependencies"])
    sec.install_firewall()
    if command == "audit":
        sys.addaudithook(
            lambda event, args: (
                (_ for _ in ()).throw(RuntimeError("LEAD_CHUNKED_AUDIT_NETWORK_DENIED"))
                if event.startswith(("socket.", "http.client."))
                else None
            )
        )
        if not (OUTPUT / "state.json").exists():
            raise ValueError("LEAD_CHUNKED_AUDIT_REQUIRES_LEDGER")
        ledger = Ledger(OUTPUT, ledger_binding)
    else:
        assert agent and context
        with sec.Scheduler(PRIVATE) as scheduler:
            ledger = Ledger(OUTPUT, ledger_binding)
            if ledger.state["status"] == "RUNNING":
                prior.safe_stop(ledger, "LEAD_CHUNKED_INTERRUPTED_NO_AUTOMATIC_RESUME")
            if ledger.state["status"] == "READY":
                try:
                    if delta != 0 or scheduler.attempts_used(TARGET) != 1:
                        raise ValueError("LEAD_CHUNKED_GLOBAL_ATTEMPT_ALREADY_SPENT")
                    scheduler.start(time.time() + 300)
                    ledger.reserve(TARGET)
                    scheduler.record_attempt(TARGET)
                    receive(plan["entry"], agent, ledger, context)
                    ledger.state["status"] = "COMPLETED_SOURCE_VALIDATION_ONLY"
                    ledger.save()
                except Exception as error:
                    reason = base.safe_reason(error)
                    if (
                        ledger.state["attempts"]
                        and ledger.state["attempts"][-1]["outcome"] == "RESERVED"
                    ):
                        attempt = ledger.state["attempts"][-1]
                        attempt["outcome"] = reason
                        fragment = OUTPUT / "response-01.part"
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
    snapshot = json.loads((PRIVATE / "prior-eight-k-post-attempts-v1.json").read_bytes())
    current = json.loads((PRIVATE / "scheduler-state.json").read_bytes())["attempts_by_url"]
    scheduler_difference(snapshot, current)
    for attempt in ledger.state["attempts"]:
        if attempt["outcome"] == "SOURCE_VALIDATED":
            raw = sec.Cache(OUTPUT).read(attempt["sha256"])
            if (
                len(raw) != attempt["bytes"]
                or prior.check_submission(raw, plan["entry"]) != attempt["validation"]
            ):
                raise ValueError("LEAD_CHUNKED_CACHE_REPLAY_FAILURE")
    result = {
        "status": ledger.state["status"],
        "stop_reason": ledger.state["stop_reason"],
        "HTTP_attempts": len(ledger.state["attempts"]),
        "received_body_bytes": ledger.state["received_body_bytes"],
        "validated_sources": sum(
            a["outcome"] == "SOURCE_VALIDATED" for a in ledger.state["attempts"]
        ),
        "event_extraction_performed": False,
        "public_times_certified": 0,
        "prior_budgets_reset": 0,
        "regressions_run": 0,
        "original_718_sample_changes": 0,
        "firewall_counters": dict.fromkeys(sec.FIREWALL_COUNTERS, 0),
    }
    base.immutable(OUTPUT / "summary.json", result)
    base.immutable(
        OUTPUT / "completion-receipt.json",
        {
            "state_sha256": sec.file_sha(OUTPUT / "state.json"),
            "summary_sha256": sec.file_sha(OUTPUT / "summary.json"),
            "binding": ledger_binding,
            "registry": plan["registry"],
        },
    )
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("command", choices=["validate", "acquire", "audit"])
    try:
        result = run(cli.parse_args().command)
        print(json.dumps(result), flush=True)
        if result["status"] == "STOPPED":
            raise SystemExit(2)
    except Exception as error:
        print(json.dumps({"status": "LEAD_CHUNKED_STOPPED", "reason": base.safe_reason(error)}))
        raise SystemExit(2) from None
