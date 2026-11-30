"""Test bounded source selection, scheduler protection and synthetic transport."""

from __future__ import annotations

import importlib.util
import io
import json
import ssl
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "older_leads_acquire_test", ROOT / "tools/corporate_events/repurchase_older_leads_acquire.py"
)
assert spec and spec.loader
m: Any = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


def entry(number: int = 1) -> dict[str, Any]:
    acc = f"0000000123-10-{number:06d}"
    return {
        "case_key": "synthetic",
        "url": "https://www.sec.gov/Archives/edgar/data/123/" + acc + ".txt",
        "accession": acc,
        "filed": "2010-04-21",
        "form": "8-K",
        "index_filer_cik": "123",
    }


def summary() -> dict[str, Any]:
    rows = []
    for number in range(1, 8):
        item = entry(number)
        rows.append(
            {
                "filing_path": item["url"].split("/Archives/", 1)[1],
                "accession": item["accession"],
                "filed": item["filed"],
                "form": item["form"],
                "cached_keyword_search_hit": True,
            }
        )
    rows.append(
        {**rows[0], "accession": "0000000123-10-999999", "cached_keyword_search_hit": False}
    )
    return {"cases": [{"case_key": "synthetic", "index_filer_cik": "123", "candidates": rows}]}


def test_plan_is_exactly_seven_preselected_keyword_leads() -> None:
    policy = json.loads(m.POLICY.read_bytes())
    source = summary()
    entries = m.selected_entries(source)
    m.validate_plan(policy, {"entries": entries}, source)
    assert len(entries) == 7
    with pytest.raises(ValueError, match="SELECTION_CHANGED"):
        m.validate_plan(policy, {"entries": entries[:-1]}, source)
    policy["automatic_retries"] = True
    with pytest.raises(ValueError, match="POLICY_INVALID"):
        m.validate_plan(policy, {"entries": entries}, source)


def test_scheduler_allows_only_one_new_attempt_per_selected_url() -> None:
    urls = {entry(1)["url"], entry(2)["url"]}
    before = {"unrelated": 5}
    m.validate_scheduler(before, {"unrelated": 5, entry(1)["url"]: 1}, urls)
    for after in (
        {"unrelated": 4},
        {"unrelated": 5, entry(1)["url"]: 2},
        {"unrelated": 5, "unregistered": 1},
    ):
        with pytest.raises(ValueError):
            m.validate_scheduler(before, after, urls)
    with pytest.raises(ValueError, match="PREVIOUS_ATTEMPT"):
        m.validate_scheduler({entry(1)["url"]: 1}, {entry(1)["url"]: 1}, urls)


class Scheduler:
    def __init__(self, used: int = 0) -> None:
        self.used = used
        self.started = 0
        self.blocked: list[str] = []
        self.holds: list[tuple[float, str]] = []

    def attempts_used(self, url: str) -> int:
        return self.used

    def start(self, deadline: float) -> None:
        self.started += 1

    def record_attempt(self, url: str) -> None:
        self.used += 1

    def block(self, reason: str) -> None:
        self.blocked.append(reason)

    def hold(self, seconds: float, reason: str) -> None:
        self.holds.append((seconds, reason))


class WireSocket:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def makefile(self, *args: Any, **kwargs: Any) -> io.BytesIO:
        return io.BytesIO(self.data)


class Connection:
    def __init__(self, wire: bytes) -> None:
        self.response = m.chunked.http.client.HTTPResponse(WireSocket(wire))
        self.response.begin()
        self.calls = 0

    def request(self, *args: Any, **kwargs: Any) -> None:
        self.calls += 1

    def getresponse(self) -> Any:
        return self.response

    def close(self) -> None:
        self.response.close()


def submission(row: dict[str, Any]) -> bytes:
    return (
        f"<SEC-DOCUMENT>example\n<SEC-HEADER>\nACCESSION NUMBER: {row['accession']}\n"
        f"CONFORMED SUBMISSION TYPE: 8-K\nFILED AS OF DATE: {row['filed'].replace('-', '')}\n"
        "CENTRAL INDEX KEY: 123\n</SEC-HEADER>\n<DOCUMENT>\n"
        "<TYPE>8-K\n<TEXT>synthetic</TEXT>\n</DOCUMENT>\n</SEC-DOCUMENT>\n"
    ).encode()


def test_single_attempt_validates_and_replays_chunked_source(tmp_path: Path) -> None:
    row = entry()
    raw = submission(row)
    body = f"{len(raw):X}\r\n".encode() + raw + b"\r\n0\r\n\r\n"
    conn = Connection(
        b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nTransfer-Encoding: chunked\r\n\r\n" + body
    )
    scheduler = Scheduler()
    old_urls, old_target = m.prior.URLS, m.chunked.TARGET
    result = m.acquire_one(
        row,
        tmp_path / "source",
        "binding",
        scheduler,
        "test contact",
        ssl.create_default_context(),
        lambda *args, **kwargs: conn,
    )
    attempt = result["attempts"][0]
    assert result["status"] == "COMPLETED_SOURCE_VALIDATION_ONLY"
    assert scheduler.started == 1 and scheduler.used == 1 and conn.calls == 1
    assert m.sec.Cache(tmp_path / "source").read(attempt["sha256"]) == raw
    assert not attempt["validation"]["public_time_certified"]
    assert m.prior.URLS is old_urls and old_target == m.chunked.TARGET


def test_denial_blocks_scheduler_and_never_retries(tmp_path: Path) -> None:
    conn = Connection(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
    scheduler = Scheduler()
    result = m.acquire_one(
        entry(),
        tmp_path / "source",
        "binding",
        scheduler,
        "test contact",
        ssl.create_default_context(),
        lambda *args, **kwargs: conn,
    )
    assert result["status"] == "STOPPED"
    assert len(result["attempts"]) == 1 and conn.calls == 1
    assert scheduler.blocked == ["LEAD_CHUNKED_HTTP_403_STOP"]


def test_rate_limit_honors_retry_after_and_blocks(tmp_path: Path) -> None:
    conn = Connection(
        b"HTTP/1.1 429 Too Many Requests\r\nContent-Length: 0\r\nRetry-After: 25\r\n\r\n"
    )
    scheduler = Scheduler()
    result = m.acquire_one(
        entry(),
        tmp_path / "source",
        "binding",
        scheduler,
        "test contact",
        ssl.create_default_context(),
        lambda *args, **kwargs: conn,
    )
    assert result["status"] == "STOPPED" and conn.calls == 1
    assert scheduler.holds == [(25.0, "LEAD_CHUNKED_HTTP_429_STOP")]
    assert scheduler.blocked == ["LEAD_CHUNKED_HTTP_429_STOP"]


def test_previously_attempted_source_never_connects(tmp_path: Path) -> None:
    scheduler = Scheduler(used=1)

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("must not connect")

    result = m.acquire_one(
        entry(),
        tmp_path / "source",
        "binding",
        scheduler,
        "test contact",
        ssl.create_default_context(),
        forbidden,
    )
    assert result["status"] == "STOPPED" and result["attempts"] == []
    assert scheduler.started == 0 and scheduler.used == 1


def test_acquisition_guard_denies_access_to_private_report() -> None:
    script = """
import sys
sys.path.insert(0, sys.argv[1])
import repurchase_older_leads_acquire as m
m.guard([])
try:
    (m.leads.PILOT / 'should-not-be-opened').read_bytes()
except Exception as error:
    assert str(error) == 'OLDER_ACQUISITION_LICENSED_REPORT_ACCESS_DENIED'
else:
    raise AssertionError('Private report access was allowed')
print('GUARD_PASS')
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(ROOT / "tools/corporate_events")],
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "GUARD_PASS"
